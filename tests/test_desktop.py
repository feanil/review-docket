"""The desktop window. The parts that need Qt are skipped where its web view is not installed."""

import http.server
import json
import os
import sys
import threading
import types

import pytest

import review_docket
from review_docket import cli, doctor
from review_docket.config import parse_config

# ------------------------------------------------------- starting the window


class Answer(http.server.BaseHTTPRequestHandler):
    body = b"{}"
    code = 200

    def do_GET(self):  # noqa: N802 (http.server's naming)
        self.send_response(self.code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args):
        pass


@pytest.fixture
def listening():
    """Start a local server that answers every request with the given JSON, and the given status, and return its port."""
    servers = []

    def start(answer: dict, code: int = 200) -> int:
        handler = type("Handler", (Answer,), {"body": json.dumps(answer).encode(), "code": code})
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
    module.run = lambda base, data_dir, keep_open=20, terminal_theme="dark", check=None, config_path=None, focus_follows_mouse=False: (
        opened.config_paths.append(config_path) or opened.followed.append(focus_follows_mouse)
        or opened.append((base, data_dir, keep_open, check)) or 0
    )
    module.complain = opened.complaints.append
    monkeypatch.setitem(sys.modules, "review_docket.desktop", module)
    # `from . import desktop` takes the package's attribute before sys.modules, and the Qt tests
    # leave the real module there: without this, a test after them would open a real window.
    monkeypatch.setattr(review_docket, "desktop", module, raising=False)
    return opened


class Opened(list):
    def __init__(self):
        super().__init__()
        self.complaints = []
        self.config_paths = []            # the configuration file each was given, for a Mac's Settings
        self.followed = []                # whether the keyboard follows the pointer in each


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


def test_the_window_is_told_whether_the_keyboard_follows_the_pointer(tmp_path, monkeypatch, fake_window):
    monkeypatch.setattr(cli, "serve_in_background", fake_server([]))
    cli.run_app(parse_config({}, base_dir=tmp_path), port=free_port(), background_sync=False)
    cli.run_app(parse_config({"desktop": {"focus_follows_mouse": True}}, base_dir=tmp_path), port=free_port(), background_sync=False)
    assert fake_window.followed == [False, True]


def test_the_window_is_told_which_configuration_file_it_was_opened_with(tmp_path, monkeypatch, fake_window):
    """For a Mac's Settings item, which opens that file."""
    config = tmp_path / "elsewhere" / "config.toml"
    config.parent.mkdir()
    config.write_text("")
    monkeypatch.setattr(cli, "serve_in_background", fake_server([]))
    assert cli.main(["--config", str(config), "app", "--port", str(free_port()), "--no-sync"]) == 0
    assert fake_window.config_paths == [config]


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
    monkeypatch.delattr(review_docket, "desktop", raising=False)           # even after the Qt tests (see fake_window)
    config = parse_config({}, base_dir=tmp_path)
    assert cli.run_app(config, port=free_port(), background_sync=False) == 1
    assert "uv sync --extra desktop" in capsys.readouterr().err             # the tests run from a clone

    # Installed as a tool, there is no clone to sync: the tool is installed again, with the extra.
    monkeypatch.setattr(doctor, "_from_checkout", lambda: False)
    assert cli.run_app(config, port=free_port(), background_sync=False) == 1
    said = capsys.readouterr().err
    assert 'uv tool install "review-docket[desktop] @ git+https://github.com/ormsbee/review-docket"' in said
    assert "uv sync" not in said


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
    """One Qt application for these tests, drawing to nothing and keeping its files out of the home directory.

    The window is as it is on Linux, whatever these run on. A test of a Mac's window says so: see on_a_mac.
    """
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

    from review_docket import desktop

    was, desktop.MAC = desktop.MAC, False
    yield QApplication.instance() or QApplication(["test"])
    desktop.MAC = was


@pytest.fixture
def on_a_mac(qt, monkeypatch):
    """The window as it is on a Mac: its keys, its menu bar. Qt here still names keys as this computer does."""
    from review_docket import desktop

    monkeypatch.setattr(desktop, "MAC", True)
    return qt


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


@needs_qt
def test_an_address_typed_in_the_github_strip_is_taken_as_a_browser_takes_it():
    from review_docket.desktop import typed_address

    pull = "https://github.com/openedx/openedx-core/pull/978"
    assert typed_address(pull) == pull
    assert typed_address(f"  {pull}#issuecomment-5 ") == pull + "#issuecomment-5"
    assert typed_address("github.com/openedx") == "https://github.com/openedx"          # with no scheme, a secure page
    assert typed_address("http://example.com/") == "http://example.com/"                # as a link from GitHub could go
    for nothing in (
        "", "   ", "two words", "javascript:alert(1)", "about:blank", "data:text/html,<b>hi</b>", "file:///home",
        "ftp://example.com/", "chrome://settings", "mailto:someone@example.com", "https://name:password@github.com/",
        "/openedx/openedx-core", "github.com:notaport/x",
    ):
        assert typed_address(nothing) is None, nothing


@needs_qt
def test_a_page_of_a_pull_request_is_told_from_anywhere_else():
    from review_docket.desktop import of_pull_request

    pull = "https://github.com/openedx/openedx-core/pull/978"
    for inside in (
        pull, pull + "/", pull + "/files", pull + "/files#diff-0123abcd", pull + "#issuecomment-55", pull + "?w=1",
        pull + "/commits/abc123", "https://github.com/OpenEdX/OpenEdX-Core/pull/978/checks", "https://www.github.com/openedx/openedx-core/pull/978",
    ):
        assert of_pull_request(inside, pull), inside
    for outside in (
        "https://github.com/openedx/openedx-core/pull/9780", "https://github.com/openedx/openedx-core/pull/97",
        "https://github.com/openedx/openedx-core/pull/979/files", "https://github.com/openedx/openedx-core/issues/978",
        "https://github.com/openedx/openedx-core", "https://github.com/openedx/openedx-core/commit/abc123",
        "https://github.com/openedx/other/pull/978", "http://github.com/openedx/openedx-core/pull/978",
        "https://github.com.evil.example/openedx/openedx-core/pull/978", "https://github.com:8443/openedx/openedx-core/pull/978",
        "https://docs.openedx.org/", "not a url",
    ):
        assert not of_pull_request(outside, pull), outside
    assert not of_pull_request(pull, "") and not of_pull_request(pull, "https://example.com/openedx/openedx-core/pull/978")


@needs_qt
def test_the_pull_request_a_github_page_is_of_is_told_by_its_address():
    from review_docket.desktop import pull_request_at

    for address in (
        "https://github.com/openedx/openedx-core/pull/978", "https://github.com/openedx/openedx-core/pull/978/",
        "https://github.com/openedx/openedx-core/pull/978/files#diff-0123", "https://github.com/openedx/openedx-core/pull/978?w=1",
        "https://github.com/openedx/openedx-core/pull/978/commits/abc123", "https://www.github.com/openedx/openedx-core/pull/978",
    ):
        assert pull_request_at(address) == ("openedx/openedx-core", 978), address
    assert pull_request_at("https://github.com/OpenEdX/Core/pull/1#issuecomment-5") == ("OpenEdX/Core", 1)
    for address in (
        "https://github.com/openedx/openedx-core", "https://github.com/openedx/openedx-core/issues/978",
        "https://github.com/openedx/openedx-core/pulls", "https://github.com/openedx/openedx-core/pull/new/branch",
        "https://github.com/openedx/pull/978", "http://github.com/openedx/openedx-core/pull/978",
        "https://github.com:8443/openedx/openedx-core/pull/978", "https://github.com.evil.example/openedx/openedx-core/pull/978",
        "https://gist.github.com/openedx/openedx-core/pull/978", "http://127.0.0.1:8642/pr/PR1", "", "not a url",
    ):
        assert pull_request_at(address) is None, address


def a_window(tmp_path, **options):
    from review_docket.desktop import DocketWindow

    return DocketWindow(BASE, tmp_path, **options)


def github(pr: str) -> str:
    """Where a pull request's GitHub tab starts: this app's own way to it, so that a test fetches nothing from GitHub."""
    return f"{BASE}/pr/{pr}/github"


def details(pr: str) -> str:
    return f"{BASE}/pr/{pr}"


def on_show(window) -> list[str]:
    """The panels the window has on beside the list, by what ADS has open: in front, or behind another as a tab."""
    return [panel for panel, dock in window.docks.items() if not dock.isClosed()]


def in_front(window) -> list[str]:
    """The panels you can see: those on, and in front of any other in their place."""
    return [panel for panel, dock in window.docks.items() if not dock.isClosed() and dock.isVisible()]


def tab_order(window, panel: str = "github") -> list[str]:
    """The panels that are tabs of one panel's place, in the order of their tabs."""
    area = window.docks[panel].dockAreaWidget()
    return [area.dockWidget(index).property("panel") for index in range(area.dockWidgetsCount())]


ALL = ["github", "claude", "details", "notes"]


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


def offline(window):
    """Keep a window's pages from fetching anything but this app's own: a test that sends a pane to GitHub fetches nothing there.

    Returns the interceptor, which must be kept for as long as the window is.
    """
    from PySide6.QtWebEngineCore import QWebEngineUrlRequestInterceptor

    class Offline(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):  # noqa: N802 (Qt's naming)
            info.block(info.requestUrl().host() not in ("127.0.0.1", "localhost"))

    guard = Offline()
    window.profile.setUrlRequestInterceptor(guard)
    return guard


def has_keyboard(window, widget) -> bool:
    focused = window.focusWidget()
    return focused is not None and (focused is widget or widget.isAncestorOf(focused))


ALL_ZOOMS_AT_REST = {"list": 1.0, "github": 1.0, "claude": 1.0, "details": 1.0, "notes": 1.0}


@needs_qt
def test_the_window_has_the_list_on_the_left_and_a_pull_requests_panels_on_the_right(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        assert window.windowTitle() == "Review Docket"
        assert window.splitter.count() == 2
        assert window.splitter.widget(0) is window.list
        # Beside it, the panels: tabs in a dock manager of their own, so that arranging them never moves the list.
        assert window.splitter.widget(1) is window.beside and window.dock_manager.parentWidget() is window.beside
        assert list(window.docks) == ALL and window.slots == window.docks
        assert all(together(window, "github", panel) for panel in ("claude", "details"))     # one place, to begin with
        assert window.list.url().toString().rstrip("/") == BASE
        assert window.profile.persistentStoragePath().startswith(str(tmp_path))    # kept with this machine's data
        # Before anything is opened the list has the window to itself: nothing is beside it, not even a placeholder.
        assert window.beside.isHidden() and not window.list.isHidden()
        assert window.view() is window.list and window.current is None and window.row is None and window.panes == {}
        assert window.github_view() is None and window.tab() is None and window.visible() == []
        assert window.list_toggle.isChecked()
        assert window.address.isReadOnly() and window.address.text() == ""
        assert not any(action.isEnabled() for action in (window.back, window.forward, window.reload, window.home, window.close_action))
        window.show_row("PR1")
        assert not window.beside.isHidden() and window.view() is window.panes["github:PR1"]
    finally:
        window.release()


@needs_qt
def test_the_panels_are_put_away_until_a_pull_request_is_chosen_and_again_by_ctrl_w(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.resize(1000, 600)
        window._sizes = [400, 600]                       # where the divider was left last time
        window.show()
        qt.processEvents()
        assert window.beside.isHidden() and window.splitter.sizes()[1] == 0 and window.splitter.sizes()[0] > 900
        # F9 cannot put the list away with nothing beside it: the window would be empty.
        window.list_key.trigger()
        qt.processEvents()
        assert not window.list.isHidden() and window.list_toggle.isChecked()

        window.show_row("PR1")                           # chosen in the list: the panels come, the divider where it was
        qt.processEvents()
        assert not window.beside.isHidden() and window.splitter.sizes()[0] == 400
        window.splitter.setSizes([300, 700])             # moved, then the panels put away with Ctrl+W
        qt.processEvents()
        window.close_action.trigger()
        qt.processEvents()
        assert window.beside.isHidden() and window.splitter.sizes()[1] == 0
        window.show_row("PR2")
        qt.processEvents()
        assert window.splitter.sizes()[0] == 300         # back where it was moved to

        # With the list put away, putting the panels away brings the list back.
        window.toggle_list(False)
        assert window.list.isHidden()
        window.close_action.trigger()
        qt.processEvents()
        assert window.beside.isHidden() and not window.list.isHidden() and window.list_toggle.isChecked()
        window.show_row("PR3")
        qt.processEvents()
        assert window.splitter.sizes()[0] == 300
        # A link followed out of the list brings the panels too, to show it.
        window.close_action.trigger()
        window.show_other("https://example.invalid/docs")
        assert not window.beside.isHidden() and window.current == "(other)"
    finally:
        window.close()
        window.release()


@needs_qt
def test_the_first_pull_request_widens_a_window_left_too_narrow_for_the_divider(qt, tmp_path):
    """The list keeps the width it was left at, so a window narrower than the two had together would squeeze the panels.

    The first time they come, the window grows to fit them. After that, its size is yours.
    """
    window = a_window(tmp_path)
    try:
        handle = window.splitter.handleWidth()
        room = window.screen().availableGeometry()       # the small screen that Qt pretends to have here
        window.move(room.topLeft())
        window.resize(500, 400)
        window._sizes = [200, 450]                       # placed while the window was wider: maximized, say
        window.show()
        qt.processEvents()
        assert window.width() == 500                     # the list alone asks for no more
        window.show_row("PR1")
        qt.processEvents()
        assert (window.width(), window.height()) == (200 + handle + 450, 400)
        assert window.splitter.sizes() == [200, 450] and window.frameGeometry().left() == room.left()

        # Only the first time: a window made narrower afterwards is left so.
        window.put_panels_away()
        window.resize(500, 400)
        qt.processEvents()
        window.show_row("PR2")
        qt.processEvents()
        assert window.width() == 500 and window.splitter.sizes()[0] == 200
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_window_widened_for_the_panels_stays_on_its_screen(qt, tmp_path):
    room = None
    # Room to grow, but not to the right: it goes left as well. Then not room enough: it takes the screen's width.
    for name, left, width, sizes in (("left", 400, 300, [100, 400]), ("most", 100, 500, [300, 2000])):
        window = a_window(tmp_path / name)
        try:
            room = window.screen().availableGeometry()
            window.resize(width, 400)
            window.move(room.left() + left, room.top())
            window._sizes = sizes
            window.show()
            qt.processEvents()
            window.show_row("PR1")
            qt.processEvents()
            frame = window.frameGeometry()
            assert frame.right() == room.right() and frame.left() >= room.left(), name
            assert window.splitter.sizes()[0] == sizes[0], name      # the list keeps its width
        finally:
            window.close()
            window.release()
    assert frame.width() == room.width()                 # the last could not have all it asked for


@needs_qt
def test_a_maximized_or_full_screen_window_is_not_resized_for_the_panels(qt, tmp_path):
    from PySide6.QtCore import Qt

    for state in (Qt.WindowState.WindowMaximized, Qt.WindowState.WindowFullScreen):
        window = a_window(tmp_path / state.name)
        try:
            window.resize(500, 400)
            window._sizes = [300, 2000]
            window.setWindowState(state)
            window.show()
            qt.processEvents()
            size = window.size()
            window.show_row("PR1")
            qt.processEvents()
            assert window.windowState() == state and window.size() == size, state.name
        finally:
            window.close()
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
        # You click in the address to copy it, then bring the details in front of GitHub. Hidden while it
        # held the keyboard, the strip would pass it on as the Tab key does, into some page's first box.
        window.show_row("PR1", "details")
        window.show_row("PR1", "github")
        window.address.setFocus()
        assert window.focusWidget() is window.address
        window.show_row("PR1", "details")
        assert in_front(window) == ["details"] and has_keyboard(window, window.view())

        # The panels put away with Ctrl+W from inside one of them: the keyboard goes to the list.
        window.close_action.trigger()
        assert window.current is None and window.beside.isHidden() and has_keyboard(window, window.list)
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_pull_request_opens_with_all_three_tabs_github_in_front_and_each_page_is_made_when_first_seen(qt, tmp_path):
    from review_docket.desktop import AppPage, GitHubPage

    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        first = window.view()
        assert (window.row, window.tab(), window.current) == ("PR1", "github", "github:PR1")
        assert isinstance(first.page(), GitHubPage) and first.page().requestedUrl().toString() == github("PR1")
        assert first.page().profile() is window.list.page().profile()               # one sign-in for all of them
        # All three, as tabs of one place in this order, with GitHub in front.
        assert on_show(window) == ALL and tab_order(window) == ALL and window.visible() == ["github"]
        assert window.reload.isEnabled() and window.close_action.isEnabled()
        # Only GitHub's page is made. The others wait, with a blank in their place, until their tabs come to the front.
        assert list(window.panes) == ["github:PR1"]
        assert window.stacks["details"].currentWidget() is window.blanks["details"]
        assert window.stacks["claude"].currentWidget() is window.blanks["claude"]

        # Its details are this app's own page about it, in a pane of its own.
        window.show_row("PR1", "details")
        page = window.view().page()
        assert (window.row, window.tab(), window.side()) == ("PR1", "details", "details")
        assert isinstance(page, AppPage) and page.requestedUrl().toString() == details("PR1")
        assert [script.name() for script in page.scripts().toList()] == ["review-docket-desktop"]
        # In front of GitHub's tab: GitHub's is the very pane that was there, with its strip.
        assert on_show(window) == ALL and together(window, "github", "details") and window.visible() == ["details"]
        assert window.github_view() is first and window.reload.isEnabled()
        assert list(window.panes) == ["github:PR1", "details:PR1"]                  # most recently in front last

        # GitHub to the front again: the very pane that was left, not a fresh load of the same address.
        first.setProperty("left_as", "files changed, with a comment half written")
        window.show_row("PR1", "github")
        assert window.view() is first and first.property("left_as") == "files changed, with a comment half written"
        assert window.docks["github"].isCurrentTab() and not window.docks["details"].isCurrentTab()
        assert list(window.panes) == ["details:PR1", "github:PR1"]
        # The next pull request has all three too, and only its GitHub page is made.
        window.show_row("PR2")
        assert on_show(window) == ALL and window.visible() == ["github"] and "details:PR2" not in window.panes
        assert window.stacks["details"].currentWidget() is window.blanks["details"]  # not PR1's, left behind it
    finally:
        window.release()


@needs_qt
def test_before_its_github_page_is_made_the_github_strip_has_nothing_to_act_on(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR2")                       # a GitHub pane, left in the GitHub panel's stack
        window.show_row("PR1", "details")            # straight to the details: PR1's GitHub page is not made yet
        assert window.github_view() is None and "github:PR1" not in window.panes
        assert not any(action.isEnabled() for action in (window.back, window.forward, window.reload, window.home, window.outside))
        assert window.close_action.isEnabled() and window.address.text() == ""
        window.go_home()
        window._browse("reload")                     # asked anyway, nothing happens to a page that is not there
        assert window.panes["github:PR2"].page().requestedUrl().toString() == github("PR2")
    finally:
        window.release()


@needs_qt
def test_each_pull_request_comes_back_with_the_panel_you_were_in_at_the_front(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1", "details")
        window.show_row("PR2")                       # never opened before: GitHub in front
        assert window.tab() == "github" and window.visible() == ["github"]
        left = window.view()

        window.show_row("PR1")                       # no panel named, as when its title is chosen in the list
        assert window.tab() == "details" and window.visible() == ["details"]
        window.show_row("PR2")
        assert window.tab() == "github" and window.view() is left
        window.show_row("PR2", "details")
        window.show_row("PR2", "github")             # then back to GitHub, in front
        window.show_row("PR1")
        window.show_row("PR2")
        assert window.tab() == "github" and on_show(window) == ALL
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


def a_shown_window(qt, tmp_path, **options):
    window = a_window(tmp_path, **options)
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

        # Put below GitHub, as a drag would. The place it left shows GitHub, as it started, not Claude's tab
        # beside it; the details are still the panel you are in.
        window.dock_manager.addDockWidget(ads.DockWidgetArea.BottomDockWidgetArea, window.docks["details"], window.docks["github"].dockAreaWidget())
        qt.processEvents()
        assert under(window, "github", "details") and in_front(window) == ["github", "details"]
        assert window.tab() == "details" and list(window.panes)[-1] == "details:PR1"
        assert window.arrangement_of("PR1")                                    # noted as it moved
        window.show_row("PR1", "github")
        qt.processEvents()
        assert in_front(window) == ["github", "details"]

        window.show_row("PR2", "details")                                      # another pull request: its own
        qt.processEvents()
        assert together(window, "github", "details")
        window.show_row("PR1")
        qt.processEvents()
        assert under(window, "github", "details") and in_front(window) == ["github", "details"]

        # Claude, never moved, is still one of GitHub's tabs.
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        qt.processEvents()
        assert on_show(window) == ALL and together(window, "github", "claude")
        assert in_front(window) == ["claude", "details"] and window.visible() == ["claude", "details"]
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_panel_an_older_arrangement_had_turned_off_comes_back_with_a_fair_share_of_the_room(qt, tmp_path):
    """Panels could once be turned off. ADS gives a place it shows again the size it had, which for one put back by an arrangement can be a sliver."""
    import PySide6QtAds as ads

    window = a_shown_window(qt, tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "details")
        window.show_row("PR1", "claude")
        window.dock_manager.addDockWidget(ads.DockWidgetArea.RightDockWidgetArea, window.docks["claude"], window.docks["github"].dockAreaWidget())
        qt.processEvents()
        assert beside(window, "github", "claude")
        # As a window from before would have written it down: Claude turned off, its place emptied and kept for it.
        # Each step a moment after the last, as with a person at the controls: the window has redrawn in between.
        window.docks["claude"].toggleView(False)
        qt.processEvents()
        window.arrangements["PR1"] = bytes(window.dock_manager.saveState().toBase64()).decode()
        window._arranged_for = None                     # what is on show now is not PR1's to note
        window.show_row("PR2")
        qt.processEvents()
        window.show_row("PR1")                           # the arrangement it was left with, put back
        qt.processEvents()
        assert on_show(window) == ALL and beside(window, "github", "claude")
        assert place(window, "claude").width() >= window.dock_manager.width() // 3
    finally:
        window.close()
        window.release()


def move_divider(window, panel: str, by: int) -> None:
    """Drag the divider after a panel's place `by` pixels along its row or column, with the mouse."""
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QCursor, QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    area = window.docks[panel].dockAreaWidget()
    splitter = area.parentWidget()
    handle = splitter.handle(splitter.indexOf(area) + 1)
    start = handle.mapToGlobal(handle.rect().center())
    end = start + (QPoint(by, 0) if splitter.orientation() == Qt.Orientation.Horizontal else QPoint(0, by))

    def send(kind, at, button, buttons) -> None:
        QCursor.setPos(at)
        event = QMouseEvent(kind, QPointF(handle.mapFromGlobal(at)), QPointF(at), button, buttons, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(handle, event)
        QTest.qWait(15)

    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    send(QEvent.Type.MouseButtonPress, start, left, left)
    send(QEvent.Type.MouseMove, end, none, left)
    send(QEvent.Type.MouseButtonRelease, end, left, none)


def even(*sizes: int) -> bool:
    return max(sizes) - min(sizes) <= 2


@needs_qt
def test_a_panel_dropped_beside_another_shares_the_room_evenly_with_it(qt, tmp_path):
    """Qt shares the room out by the sizes the places had last, and the place every pull request starts
    with was sized before the window was on show: the panel dropped beside it would take nearly all of it."""
    import PySide6QtAds as ads

    side = ads.DockWidgetArea
    window = a_shown_window(qt, tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1")
        drop(window, "claude", side.RightDockWidgetArea, onto="github")
        assert beside(window, "github", "claude")
        assert even(place(window, "github").width(), place(window, "claude").width())
        # A third beside them: three even columns.
        drop(window, "details", side.RightDockWidgetArea, onto="claude")
        assert beside(window, "github", "claude") and beside(window, "claude", "details")
        assert even(*(place(window, panel).width() for panel in ALL))
        # A panel alone in its place takes the whole place with it, and that place shares evenly as well.
        drop(window, "claude", side.LeftDockWidgetArea, onto="github")
        assert beside(window, "claude", "github") and beside(window, "github", "details")
        assert even(*(place(window, panel).width() for panel in ALL))

        # One over the other, from the place they start in.
        window.reset_arrangement()
        qt.processEvents()
        drop(window, "details", side.BottomDockWidgetArea, onto="github")
        assert under(window, "github", "details")
        assert even(place(window, "github").height(), place(window, "details").height())
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_drop_shares_out_only_the_room_it_lands_in(qt, tmp_path):
    """The places an arrangement put back were not dropped: a drop afterwards leaves the sizes you gave them."""
    import PySide6QtAds as ads

    side = ads.DockWidgetArea
    window = a_shown_window(qt, tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1")
        drop(window, "claude", side.RightDockWidgetArea, onto="github")
        move_divider(window, "github", 300)
        wide, narrow = place(window, "github").width(), place(window, "claude").width()
        assert wide - narrow > 500
        window.show_row("PR2")
        qt.processEvents()
        window.show_row("PR1")
        qt.processEvents()
        assert (place(window, "github").width(), place(window, "claude").width()) == (wide, narrow)
        # The details go under Claude: the two share Claude's column, which keeps its width.
        drop(window, "details", side.BottomDockWidgetArea, onto="claude")
        assert under(window, "claude", "details")
        assert (place(window, "github").width(), place(window, "claude").width()) == (wide, narrow)
        assert even(place(window, "claude").height(), place(window, "details").height())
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
        assert together(window, "github", "claude") and on_show(window) == ALL
        # And one that gets out anyway is put back once it is let go of, still on.
        window.dock_manager.addDockWidgetFloating(window.docks["claude"])
        assert window.docks["claude"].isFloating()
        QTest.qWait(400)
        assert not window.docks["claude"].isFloating() and not window.dock_manager.floatingWidgets()
        assert on_show(window) == ALL and together(window, "github", "claude")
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
        assert window.arrangement_of("PR1")                                     # noted, for this pull request
        drop(window, "details", ads.DockWidgetArea.CenterDockWidgetArea, onto="claude")
        assert together(window, "claude", "details") and window.tab() == "details"     # in front of its new place
        assert not any(dock.isFloating() for dock in window.docks.values()) and on_show(window) == ALL
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_tab_dragged_out_of_its_place_leaves_the_one_you_were_in_before_it_in_front_there(qt, tmp_path):
    """ADS would bring forward the tab beside the one dragged: the details after Claude, or Claude before them."""
    import PySide6QtAds as ads

    def fronts(panel: str) -> bool:
        """Whether a panel's tab is the one marked as in front of its place."""
        return window.docks[panel].tabWidget().isActiveTab()

    side = ads.DockWidgetArea
    window = a_shown_window(qt, tmp_path)
    try:
        # GitHub in front, and Claude's tab dragged out beside it. Pressed, Claude came to the front before it went.
        window.show_row("PR1")
        drop(window, "claude", side.RightDockWidgetArea, onto="github")
        assert beside(window, "github", "claude") and together(window, "github", "details")
        assert in_front(window) == ["github", "claude"] and fronts("github") and not fronts("details")
        assert window.tab() == "claude"                                   # still the panel you are in
        assert "details:PR1" not in window.panes                         # not made for its moment in front

        # The last tab, whose neighbor is Claude's: the one you were in before it comes back instead.
        window.show_row("PR2", "claude")
        window.show_row("PR2", "github")
        drop(window, "details", side.RightDockWidgetArea, onto="github")
        assert beside(window, "github", "details") and in_front(window) == ["github", "details"]
        assert window.tab() == "details"

        # Opened with Claude in front, none of the others yet seen: GitHub's tab, as they start.
        window.show_row("PR3", "claude")
        drop(window, "claude", side.RightDockWidgetArea, onto="github")
        assert beside(window, "github", "claude") and in_front(window) == ["github", "claude"]
        assert window.tab() == "claude" and "details:PR3" not in window.panes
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
def test_no_tab_can_be_closed_by_a_button_or_a_middle_click(qt, tmp_path):
    import PySide6QtAds as ads
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QCursor
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QAbstractButton

    closable = ads.CDockWidget.DockWidgetFeature.DockWidgetClosable

    def middle_click(panel: str) -> None:
        """ADS would close a tab only if the pointer is still on it when the button comes up, so it is put there."""
        tab = window.docks[panel].tabWidget()
        QCursor.setPos(tab.mapToGlobal(tab.rect().center()))
        QTest.mouseClick(tab, Qt.MouseButton.MiddleButton)
        qt.processEvents()

    window = a_shown_window(qt, tmp_path)
    try:
        window.show_row("PR1", "details")
        for dock in window.docks.values():
            assert not dock.features() & closable
            button = dock.tabWidget().findChild(QAbstractButton, "tabCloseButton")
            assert button is None or button.isHidden()
        middle_click("details")
        middle_click("github")
        assert on_show(window) == ALL and window.tab() == "details"
        # Nor does a place have a button that closes its tabs.
        strip = window.docks["github"].dockAreaWidget().titleBar()
        assert not any(button.isVisible() for button in strip.findChildren(QAbstractButton) if "close" in button.objectName().lower())
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_place_that_has_been_deleted_saying_its_tab_changed_is_ignored(qt, tmp_path):
    """The docking library can still say a place's front tab changed after the place has been deleted."""
    import PySide6QtAds as ads
    from PySide6.QtTest import QTest
    from shiboken6 import isValid

    window = a_shown_window(qt, tmp_path)
    try:
        window.show_row("PR1", "details")
        window.dock_manager.addDockWidget(ads.DockWidgetArea.RightDockWidgetArea, window.docks["details"], window.docks["github"].dockAreaWidget())
        QTest.qWait(50)
        gone = window.docks["details"].dockAreaWidget()
        window.dock_manager.addDockWidgetTabToArea(window.docks["details"], window.docks["github"].dockAreaWidget())
        QTest.qWait(50)                                  # emptied, and deleted once the event loop turns
        assert not isValid(gone)
        before = (window.current, list(window.panes))
        window._tab_choosing(gone)
        window._tab_chosen(gone)
        assert (window.current, list(window.panes)) == before
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_tab_brought_to_the_front_is_the_pane_in_front_and_takes_the_keyboard_from_the_one_it_covers(qt, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from review_docket.desktop import START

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

        # A tab chosen for the first time has its page made then, and not before.
        assert f"{START}PR1" not in window.panes
        QTest.mouseClick(window.docks["claude"].tabWidget(), Qt.MouseButton.LeftButton)
        qt.processEvents()
        assert window.current == f"{START}PR1" and window.stacks["claude"].currentWidget() is window.panes[f"{START}PR1"]
        assert window.panes[f"{START}PR1"].page().requestedUrl().toString() == f"{BASE}/pr/PR1/claude"
    finally:
        window.close()
        window.release()


@needs_qt
def test_arrangements_are_remembered_from_one_run_to_the_next(qt, tmp_path):
    import PySide6QtAds as ads

    first = a_shown_window(qt, tmp_path)
    first.show_row("PR1", "details")
    first.dock_manager.addDockWidget(ads.DockWidgetArea.BottomDockWidgetArea, first.docks["details"], first.docks["github"].dockAreaWidget())
    qt.processEvents()
    first.show_row("PR2")                            # left as it started, tabs of one place: nothing to remember
    first.show_row("PR3", "details")
    first.show_row("PR2")                            # PR3 left with its details in front of GitHub: remembered
    assert "PR3" in first.arrangements
    first.show_row("PR3", "github")
    first.show_row("PR2")                            # and then as it started: forgotten again
    first._save_state(layout=False)                  # as it would be a moment later
    # Written down as it happens, so that it survives the window being killed.
    kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
    assert list(kept["layouts"]) == ["PR1"] and kept["layouts"]["PR1"] == {"docking": first.arrangement_of("PR1")}
    assert first.arrangement_of("PR1") != ""
    first.close()
    first.release()

    again = a_shown_window(qt, tmp_path)
    try:
        assert list(again.arrangements) == ["PR1"]
        again.show_row("PR1")
        qt.processEvents()
        assert on_show(again) == ALL and under(again, "github", "details")
        # The details, in view in a place of their own, have their page made at once; Claude, behind GitHub, not yet.
        assert again.panes["details:PR1"].page().requestedUrl().toString() == details("PR1")
        assert again.visible() == ["github", "details"] and "claude" not in {view.property("tab") for view in again.panes.values()}
        again.show_row("PR2")
        assert together(again, "github", "details")
    finally:
        again.close()
        again.release()

    # A damaged note of them is ignored, not fatal. Widths written down before the docks, and Qt's own docks'
    # arrangement after, mean nothing to ADS, and nor do the panels once turned on: every pull request has all three.
    (tmp_path / "desktop" / "window.json").write_text(json.dumps({"layouts": {
        "PR1": {"panels": ["wiki"]}, "PR2": 7, "PR3": {"panels": ["details", "wiki"], "docking": 5},
        "PR4": {"panels": ["github"]}, "PR5": {"panels": "details"},
        "PR6": {"panels": ["github", "details"], "widths": {"github": 700, "details": 300}},
        "PR7": {"panels": ["github", "details"], "docking": "not base64 at all!"},
        "PR8": {"panels": ["github", "details"], "docking": "AAAA"},
        "PR9": {"panels": ["github", "details"], "arrangement": "AAAA/wAAAAD9AAAAAQ=="},
        "PR10": {"docking": "AAAB"},
    }}))
    fresh = a_shown_window(qt, tmp_path)
    try:
        assert fresh.arrangements == {"PR8": "AAAA", "PR10": "AAAB"}
        fresh.show_row("PR8")                        # something ADS cannot make sense of: tabs of one place, as at first
        qt.processEvents()
        assert on_show(fresh) == ALL and tab_order(fresh) == ALL and fresh.tab() == "github"
    finally:
        fresh.close()
        fresh.release()
    (tmp_path / "desktop" / "window.json").write_text('{"layouts": ["PR1"]}')
    fresh = a_window(tmp_path)
    assert fresh.arrangements == {}
    fresh.release()


@needs_qt
def test_what_a_window_from_before_the_panels_wrote_down_keeps_its_zoom_and_nothing_else(qt, tmp_path):
    """Before the panels there were tabs. Details was History for a day, and Claude was Review."""
    (tmp_path / "desktop").mkdir()
    (tmp_path / "desktop" / "window.json").write_text(
        '{"zoom": {"list": 1.25, "github": 1.1, "claude": 1.0, "history": 1.5},'
        ' "tabs": {"PR1": "history", "PR2": "review", "PR3": "details", "PR4": "github"}, "list": false}'
    )
    window = a_window(tmp_path)
    try:
        assert window.zoom == {"list": 1.25, "github": 1.1, "claude": 1.0, "details": 1.5, "notes": 1.5}
        assert window.arrangements == {}
        # The list was put away when the window last closed. Nothing is beside it now, so it is on show.
        assert not window.list.isHidden() and window.list_toggle.isChecked()
        window.show_row("PR1")
        assert window.tab() == "github"
        window.show_row("PR1", "details")
        assert window.view().zoomFactor() == pytest.approx(1.5)
        # Written down again, the tabs and the list's state are gone.
        window.show_row("PR4")
        window._save_state(layout=False)
        kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
        assert "tabs" not in kept and "list" not in kept and list(kept["layouts"]) == ["PR1"]
        assert "history" not in kept["zoom"] and kept["zoom"]["details"] == 1.5
    finally:
        window.release()


@needs_qt
def test_only_so_many_arrangements_are_remembered(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    monkeypatch.setattr(desktop, "KEPT_LAYOUTS", 2)
    window = a_window(tmp_path, keep_open=1)
    try:
        for pr in ("PR1", "PR2", "PR3", "PR4"):
            window.show_row(pr, "details")            # each left with its details in front, as the next comes
        assert list(window.arrangements) == ["PR2", "PR3"]            # the longest unseen is let go
    finally:
        window.release()


@needs_qt
def test_a_github_panel_opens_again_on_the_page_it_was_left_on_once_its_pane_is_gone(qt, tmp_path):
    from PySide6.QtCore import QUrl

    pull = "https://github.com/openedx/openedx-core/pull/1"
    state = tmp_path / "desktop" / "window.json"

    def kept() -> dict:
        try:
            return json.loads(state.read_text())
        except (OSError, ValueError):
            return {}

    first = a_window(tmp_path, keep_open=1)
    guard = offline(first)
    try:
        first.addresses["PR1"] = pull                    # where the server said the pull request is
        first.show_row("PR1")
        first.panes["github:PR1"].setUrl(QUrl(pull + "/files"))
        assert wait_for(lambda: first.left_on == {"PR1": pull + "/files"})
        # Its pane closed to make room for another, it opens again on its files. Home is still its pull request.
        first.show_row("PR2")
        assert "github:PR1" not in first.panes
        first.show_row("PR1")
        pane = first.panes["github:PR1"]
        assert pane.page().requestedUrl().toString() == pull + "/files" and pane.property("home") == github("PR1")
        # The app's own page, which sends the pane on to GitHub, is passed through on the way, and is not noted.
        first.go_home()
        assert wait_for(lambda: pane.url().toString() == github("PR1"))
        assert first.left_on == {"PR1": pull + "/files"}
        # Back on its pull request's own page, there is nothing to remember: a new pane starts there anyway.
        pane.setUrl(QUrl(pull))
        assert wait_for(lambda: first.left_on == {})
        pane.setUrl(QUrl(pull + "/commits"))
        assert wait_for(lambda: first.left_on == {"PR1": pull + "/commits"})
        # A page that is no pull request's is not one to note.
        first.show_other("https://example.invalid/docs")
        qt.processEvents()
        assert first.left_on == {"PR1": pull + "/commits"}
        # Written down a moment later, so that it survives the window being killed.
        assert wait_for(lambda: kept().get("left_on") == {"PR1": pull + "/commits"})
    finally:
        first.close()
        first.release()
        del guard

    again = a_window(tmp_path)
    guard = offline(again)
    try:
        assert again.left_on == {"PR1": pull + "/commits"}
        again.show_row("PR1")
        assert again.panes["github:PR1"].page().requestedUrl().toString() == pull + "/commits"
        # Only the GitHub panel's page is kept: the details start at their own.
        again.show_row("PR1", "details")
        assert again.panes["details:PR1"].page().requestedUrl().toString() == details("PR1")
    finally:
        again.release()
        del guard

    # Nothing but a web page that is not this app's own is taken from what was written down.
    state.write_text(json.dumps({"left_on": {
        "PR1": pull, "PR2": 7, "PR3": "javascript:alert(1)", "PR4": "file:///etc/passwd", "PR5": github("PR5"),
        "PR6": "https://me:secret@github.com/openedx", "PR7": "not an address", "": pull,
        "PR8": "https://github.com/" + "x" * 9000, "PR" * 200: pull,
    }}))
    fresh = a_window(tmp_path)
    assert fresh.left_on == {"PR1": pull}
    fresh.release()
    state.write_text('{"left_on": ["PR1"]}')
    fresh = a_window(tmp_path)
    assert fresh.left_on == {}
    fresh.release()


@needs_qt
def test_only_so_many_github_pages_are_remembered(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    monkeypatch.setattr(desktop, "KEPT_LAYOUTS", 2)
    window = a_window(tmp_path)
    try:
        for pr in ("PR1", "PR2", "PR3"):
            window._note_left_on(pr, f"https://github.com/openedx/openedx-core/pull/{pr[2:]}/files")
        assert list(window.left_on) == ["PR2", "PR3"]            # the longest unseen is let go
        window.show_row("PR2")
        window._note_left_on("PR4", "https://github.com/openedx/openedx-core/pull/4/files")
        assert list(window.left_on) == ["PR2", "PR4"]            # shown since, PR2 is no longer the longest unseen
    finally:
        window.release()


@needs_qt
def test_the_reset_button_puts_a_pull_requests_tabs_back_as_they_started(qt, tmp_path):
    import PySide6QtAds as ads

    window = a_shown_window(qt, tmp_path)
    try:
        button = window.reset_tabs
        # A picture, not a word, that says what it does when the pointer rests on it.
        assert button.text() == "" and not button.icon().pixmap(18, 18).isNull() and button.accessibleName() == "Reset tabs"
        assert button.toolTip().startswith("Reset tabs:") and "GitHub in front" in button.toolTip()
        assert not button.isEnabled()                                    # nothing on show to reset

        # PR1's details below GitHub, Claude in front of GitHub; PR2's details beside GitHub.
        window.learn("PR1", SESSION)
        window.show_row("PR1", "details")
        details_pane = window.view()
        window.dock_manager.addDockWidget(ads.DockWidgetArea.BottomDockWidgetArea, window.docks["details"], window.docks["github"].dockAreaWidget())
        window.show_row("PR1", "claude")
        qt.processEvents()
        assert under(window, "github", "details") and window.visible() == ["claude", "details"]
        window.show_row("PR2", "details")
        window.dock_manager.addDockWidget(ads.DockWidgetArea.RightDockWidgetArea, window.docks["details"], window.docks["github"].dockAreaWidget())
        qt.processEvents()
        theirs = window.arrangement_of("PR2")
        assert theirs and button.isEnabled()

        window.show_row("PR1")
        qt.processEvents()
        window.activateWindow()
        details_pane.setFocus()                                         # reading the details, below GitHub
        qt.processEvents()
        button.click()
        qt.processEvents()
        # Tabs of one place, in order, GitHub in front, and nothing of the old arrangement kept.
        assert all(together(window, "github", panel) for panel in ("claude", "details"))
        assert tab_order(window) == ALL and window.tab() == "github" and window.visible() == ["github"]
        assert "PR1" not in window.arrangements and window.arrangement_of("PR2") == theirs     # only this pull request's
        # Each page is kept as it was, and the keyboard, put behind another tab, has gone to GitHub's.
        assert window.panes["details:PR1"] is details_pane and CLAUDE in window.panes
        assert has_keyboard(window, window.panes["github:PR1"])
        # Written down, a moment later, as forgotten.
        window._save_state(layout=False)
        kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
        assert "PR1" not in kept["layouts"] and kept["layouts"]["PR2"] == {"docking": theirs}
        # Going away and back, it stays as it started; the other keeps its own.
        window.show_row("PR2")
        qt.processEvents()
        assert beside(window, "github", "details")
        window.show_row("PR1")
        qt.processEvents()
        assert tab_order(window) == ALL and "PR1" not in window.arrangements

        # With the keyboard in the list, it stays there.
        window.show_row("PR1", "details")
        window.list.setFocus()
        qt.processEvents()
        button.click()
        assert window.tab() == "github" and has_keyboard(window, window.list)
        # A page that is no pull request's has only GitHub's tab: nothing to reset.
        window.show_other("https://example.invalid/docs")
        assert not button.isEnabled()
        window.reset_arrangement()                                       # asked anyway, nothing happens
        assert window.current == "(other)"
    finally:
        window.close()
        window.release()


@needs_qt
def test_the_close_button_puts_the_panels_away_and_their_row_brings_them_back_as_they_were(qt, tmp_path):
    import PySide6QtAds as ads

    window = a_shown_window(qt, tmp_path)
    try:
        said = []
        window.list.page().runJavaScript = lambda script, *more: said.append(script)
        button = window.close_panels
        # A picture, not a word, at the very end of the strip, that says what it does when the pointer rests on it.
        assert button.text() == "" and not button.icon().pixmap(18, 18).isNull() and button.accessibleName() == "Close panels"
        assert button.toolTip().startswith("Close panels (Ctrl+W):") and "whole window" in button.toolTip()
        strip = window.strip.layout()
        assert strip.indexOf(button) == strip.count() - 1 and strip.indexOf(window.reset_tabs) < strip.indexOf(button)

        # PR1 seen, then PR2 on show with its details beside GitHub and the keyboard in them.
        window.show_row("PR1")
        window.show_row("PR2", "details")
        window.dock_manager.addDockWidget(ads.DockWidgetArea.RightDockWidgetArea, window.docks["details"], window.docks["github"].dockAreaWidget())
        window.splitter.setSizes([500, 1100])
        qt.processEvents()
        sizes = window.splitter.sizes()
        kept = dict(window.panes)
        window.activateWindow()
        kept["details:PR2"].setFocus()
        qt.processEvents()

        button.click()
        qt.processEvents()
        # The list has the whole window, and the keyboard, and nothing is on show beside it.
        assert window.beside.isHidden() and window.splitter.sizes()[1] == 0 and not window.list.isHidden()
        assert window.current is None and window.row is None and window.view() is window.list and window.visible() == []
        assert has_keyboard(window, window.list)
        assert window.status is None and window.reason.text() == "" and not window.close_action.isEnabled()
        # Nothing was closed: every pane is kept, and the list is told so, with no row on show.
        assert window.panes == kept
        told = json.loads(said[-1].split("window.reviewDocketPanes(", 1)[1][:-1])
        assert (told["row"], told["tab"], told["panels"], told["rows"]) == (None, None, [], ["PR1", "PR2"])

        # Its row brings it back just as it was: the same pages, arranged as they were, the divider where it was.
        window.show_row("PR2")
        qt.processEvents()
        assert not window.beside.isHidden() and window.splitter.sizes() == sizes
        assert window.view() is kept["details:PR2"] and window.tab() == "details" and beside(window, "github", "details")
        assert window.panes["github:PR2"] is kept["github:PR2"]

        # With the list put away, closing the panels brings it back.
        window.toggle_list(False)
        assert window.list.isHidden()
        button.click()
        qt.processEvents()
        assert window.beside.isHidden() and not window.list.isHidden() and window.list_toggle.isChecked()
        # And the window opens next time with the list alone, as it was left.
        window._save_state(layout=True)
        assert "beside" not in json.loads((tmp_path / "desktop" / "window.json").read_text())

        # A page that is no pull request's is put away too, and with nothing on show, asking again does nothing.
        window.show_other("https://example.invalid/docs")
        button.click()
        assert window.beside.isHidden() and window.current is None and "(other)" in window.panes
        window.put_panels_away()
        assert window.beside.isHidden() and not window.list.isHidden()
    finally:
        window.close()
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
        # From the details, with no GitHub page made yet, such a link brings GitHub forward, starting at the comment.
        window.show_row("PR2", "details")
        assert "github:PR2" not in window.panes
        window.show_row("PR2", "github", address=github("PR2") + "?comment=3", exact=True)
        assert window.tab() == "github" and window.visible() == ["github"]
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
def test_the_github_strip_looks_like_chromes_and_its_address_shows_a_text_cursor(qt, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon

    def strongest(action, mode) -> int:
        picture = action.icon().pixmap(20, 20, mode).toImage()
        return max(picture.pixelColor(x, y).alpha() for x in range(picture.width()) for y in range(picture.height()))

    window = a_window(tmp_path)
    try:
        buttons = (window.back, window.forward, window.reload, window.home, window.outside)
        for action in buttons:
            # Pictures of our own, a little quieter than the words, and fainter while the button cannot be used.
            assert 0 < strongest(action, QIcon.Mode.Disabled) < strongest(action, QIcon.Mode.Normal) < 255, action.text()
            assert "border-radius: 15px" in window.bar.widgetForAction(action).styleSheet()      # a circle on hover
        # Open in browser is a picture like the rest, with its words in its tooltip. Closing has a key and no button.
        assert window.bar.widgetForAction(window.outside).toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly
        assert window.outside.toolTip() == "Open this page in your usual browser"
        assert window.bar.widgetForAction(window.close_action) is None and window.close_action in window.actions()
        # The desktop goes from light to dark: the pictures are drawn again, in the words' new color.
        before = [action.icon().cacheKey() for action in buttons]
        window._tint_all()
        assert all(action.icon().cacheKey() != key for action, key in zip(buttons, before, strict=True))
        # The address cannot be typed in while there is no page in the panel to send anywhere. Once there is one, it can,
        # and the pointer says so. It is a pill of its own, ringed in the theme's highlight while the keyboard is in it.
        assert window.address.isReadOnly()
        window.show_row("PR1")
        assert not window.address.isReadOnly() and window.address.cursor().shape() == Qt.CursorShape.IBeamCursor
        assert "border-radius: 15px" in window.address.styleSheet() and "palette(highlight)" in window.address.styleSheet()
        # So are the find box's buttons pictures of our own, drawn again with the strip's.
        finding = (window.finder.previous, window.finder.next, window.finder.closer)
        before = [button.icon().cacheKey() for button in finding]
        assert not any(button.icon().isNull() for button in finding)
        window._tint_all()
        assert all(button.icon().cacheKey() != key for button, key in zip(finding, before, strict=True))
    finally:
        window.release()


@needs_qt
def test_only_so_many_pull_requests_keep_their_panes_and_the_longest_unseen_goes_first(qt, tmp_path):
    window = a_window(tmp_path, keep_open=2)
    try:
        window.show_row("PR1")
        window.show_row("PR1", "details")           # two panes, but one pull request
        window.show_row("PR2")
        assert list(window.panes) == ["github:PR1", "details:PR1", "github:PR2"]
        window.show_row("PR1")                      # looked at again, so PR2 is now the longest unseen
        window.show_row("PR3")
        assert list(window.panes) == ["github:PR1", "details:PR1", "github:PR3"]
        assert window.stacks["github"].count() == 3 and window.stacks["details"].count() == 2   # and each one's blank
        assert window.row == "PR3"
        # A pull request's panes go together: none of the first is left behind.
        window.show_row("PR4")
        assert list(window.panes) == ["github:PR3", "github:PR4"]
        # How it was arranged is not forgotten with its panes.
        assert "PR1" in window.arrangements
    finally:
        window.release()


@needs_qt
def test_twenty_pull_requests_keep_their_panes_unless_the_configuration_says_otherwise(qt, tmp_path):
    from review_docket.desktop import KEEP_OPEN

    assert KEEP_OPEN == 20 and parse_config({}, base_dir=tmp_path).desktop.keep_open == 20


@needs_qt
def test_a_pull_requests_github_panel_starts_on_github_when_the_list_says_where_it_is(qt, tmp_path):
    """Not by way of this app's own page for it, which sends it on to GitHub: the address there would show it for a
    moment. Home is still that page, which goes wherever the pull request is now."""
    window = a_window(tmp_path)
    guard = offline(window)
    ask = asking(window.list.page())
    pull = "https://github.com/openedx/openedx-core/pull/1"
    try:
        assert ask("row", id="PR1", tab="details", session="", github=pull) is False
        assert "github:PR1" not in window.panes                   # not yet seen, and so not yet made
        assert ask("row", id="PR1", tab="github", session="", github=pull) is False
        pane = window.panes["github:PR1"]
        assert pane.page().requestedUrl().toString() == pull and pane.property("home") == github("PR1")
        # A masked row names no repository, and gives this app's way there: that is where its panel starts.
        assert ask("row", id="PR2", tab="github", session="", github=github("PR2")) is False
        assert window.panes["github:PR2"].page().requestedUrl().toString() == github("PR2")
        # Nor is a link to one comment, or a page that is no pull request's, taken for where a pull request is.
        assert ask("row", id="PR3", tab="details", session="", github=pull + "#issuecomment-5", exact="1") is False
        assert ask("row", id="PR4", tab="details", session="", github="https://github.com/openedx") is False
        assert "PR3" not in window.addresses and "PR4" not in window.addresses
        window.show_row("PR4", "github")
        assert window.panes["github:PR4"].page().requestedUrl().toString() == github("PR4")
    finally:
        window.release()
        del guard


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
        assert on_show(window) == ALL and window.tab() == "details"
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
        assert window.row == "PR1" and on_show(window) == ALL

        # Ordinary pages of the app load in the list as usual, and so do things inside its pages.
        assert page.acceptNavigationRequest(QUrl(BASE + "/?q=cache"), clicked, True) is True
        assert page.acceptNavigationRequest(QUrl("https://example.invalid/frame"), clicked, False) is True
        # A plain link elsewhere, or a request for a new window, goes to a pane that belongs to no pull request.
        elsewhere = QUrl("https://example.invalid/somewhere")
        assert page.acceptNavigationRequest(elsewhere, clicked, True) is False
        assert window.current == "(other)" and window.row is None and window.view().page().requestedUrl() == elsewhere
        assert on_show(window) == ["github"] and window.visible() == ["github"] and not window.bar.isHidden()
        assert page.createWindow(QWebEnginePage.WebWindowType.WebBrowserTab) is window.panes["(other)"].page()
        # Links in a GitHub pane that ask for a new browser tab stay in it.
        gh = window.panes["github:PR1"].page()
        assert gh.createWindow(QWebEnginePage.WebWindowType.WebBrowserTab) is gh
        # Ctrl+W puts the odd page away as it does a pull request's panels: it is kept, and nothing comes in its place.
        window.close_action.trigger()
        assert window.current is None and window.row is None and window.beside.isHidden() and "(other)" in window.panes
    finally:
        window.release()


@needs_qt
def test_the_list_is_told_what_is_on_show_and_what_is_kept_behind_it(qt, tmp_path):
    import PySide6QtAds as ads

    window = a_window(tmp_path)
    try:
        said = []
        window.list.page().runJavaScript = lambda script, *more: said.append(script)

        def last() -> dict:
            script = said[-1]
            assert script.startswith("window.reviewDocketPanes && window.reviewDocketPanes(")
            return json.loads(script.split("window.reviewDocketPanes(", 1)[1][:-1])

        # The panels you can see: those of the pull request on show that are in front of their places.
        window.show_row("PR1")
        assert last() == {"row": "PR1", "tab": "github", "panels": ["github"], "rows": ["PR1"], "terminals": [], "review": None}
        window.learn("PR2", SESSION)
        window.show_row("PR2", "claude")
        assert last() == {
            "row": "PR2", "tab": "claude", "panels": ["claude"], "rows": ["PR1", "PR2"],
            "terminals": [SESSION], "review": SESSION,
        }
        window.show_row("PR2", "details")
        assert last()["tab"] == "details" and last()["panels"] == ["details"]
        assert last()["terminals"] == [SESSION]                              # behind another tab, still running
        # Moved out from among the tabs, a panel is in view beside the others, and the list is told. The place
        # it left shows the tab you were in before it.
        window.dock_manager.addDockWidget(ads.DockWidgetArea.RightDockWidgetArea, window.docks["details"], window.docks["github"].dockAreaWidget())
        qt.processEvents()
        assert last()["panels"] == ["claude", "details"] and last()["tab"] == "details"
        window.show_row("PR2", "github")
        assert last()["panels"] == ["github", "details"]
        window.show_other("https://example.invalid/docs")
        assert (last()["row"], last()["tab"], last()["panels"], last()["rows"]) == (None, None, [], ["PR1", "PR2"])
        window.close_action.trigger()                # put away, nothing closed
        assert last() == {"row": None, "tab": None, "panels": [], "rows": ["PR1", "PR2"], "terminals": [SESSION], "review": None}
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
    first.show_row("PR1")
    first.splitter.setSizes([250, 450])
    first.show()
    qt.processEvents()
    kept_sizes = first.splitter.sizes()
    first.close()
    first.release()
    kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
    assert kept["splitter"] == kept_sizes and kept["geometry"] and "list" not in kept

    again = a_window(tmp_path)
    try:
        again.show()
        qt.processEvents()
        assert (again.width(), again.height()) == (700, 500)
        assert again.beside.isHidden()              # nothing beside the list until a pull request is chosen
        again.show_row("PR1")
        qt.processEvents()
        assert again.splitter.sizes() == kept_sizes
    finally:
        again.close()
        again.release()

    # Closed with nothing beside the list, the divider's place is the one it had while something was.
    kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
    assert kept["splitter"] == kept_sizes

    # A damaged file is ignored, not fatal.
    (tmp_path / "desktop" / "window.json").write_text("{not json")
    fresh = a_window(tmp_path)
    assert fresh.splitter.count() == 2
    fresh.release()


@needs_qt
def test_the_list_can_be_put_away_and_brought_back_and_is_on_show_whenever_the_window_opens(qt, tmp_path):
    first = a_window(tmp_path)
    first.resize(700, 500)
    first.show_row("PR1")
    first.splitter.setSizes([250, 450])
    first.show()
    qt.processEvents()
    kept_sizes = first.splitter.sizes()
    first.list.setFocus()
    first.list_toggle.click()                   # the switch, as with the pointer
    qt.processEvents()
    assert first.list.isHidden() and not first.list_toggle.isChecked()
    assert has_keyboard(first, first.view())    # not left in what was put away
    first.close()                               # the divider's place is the one from before the list went
    first.release()
    assert json.loads((tmp_path / "desktop" / "window.json").read_text())["splitter"] == kept_sizes

    again = a_window(tmp_path)
    try:
        again.show()
        qt.processEvents()
        # The list is on show when the window opens, however it was left: the pull request from last time may be gone.
        assert not again.list.isHidden() and again.list_toggle.isChecked()
        again.show_row("PR1")
        again.toggle_list(False)
        again.toggle_list(True)
        qt.processEvents()
        assert not again.list.isHidden() and again.list_toggle.isChecked() and again.splitter.sizes() == kept_sizes
    finally:
        again.close()
        again.release()


def standing() -> dict:
    """What the server says of a pull request on the list, with a review for its Claude panel."""
    return {"tracked": True, "lane": "their_turn", "lane_title": "Their turn", "reason": "Waiting on the author.",
            "times": "2h", "said": "Waiting on someone else for 2 hours", "review": SESSION}


def last_time(tmp_path, **beside) -> None:
    """Write down what was beside the list when the window last closed, as the window would."""
    (tmp_path / "desktop").mkdir(exist_ok=True)
    (tmp_path / "desktop" / "window.json").write_text(json.dumps({"beside": beside}))


def kept_beside(tmp_path):
    return json.loads((tmp_path / "desktop" / "window.json").read_text()).get("beside")


def reopened(window, monkeypatch) -> list:
    """Have the window open last time's pull request again, and return a list that the server's answer is added to
    once the window has taken it."""
    answered = []
    took = window._reopen_came
    monkeypatch.setattr(window, "_reopen_came", lambda reply: (took(reply), answered.append(True)))
    window.reopen()
    return answered


@needs_qt
def test_the_pull_request_beside_the_list_when_the_window_closed_is_there_again_when_it_opens(qt, tmp_path, listening, monkeypatch):
    from review_docket.desktop import DocketWindow

    base = f"http://127.0.0.1:{listening(standing())}"
    first = DocketWindow(base, tmp_path)
    guard = offline(first)
    first.resize(700, 500)
    first.show_row("PR2")
    first.show_row("PR1", "details")                # on show when the window closes, with its details in front
    first.splitter.setSizes([250, 450])
    first.show()
    qt.processEvents()
    kept_sizes = first.splitter.sizes()
    first.close()
    first.release()
    del guard
    # On this machine only, with the window's size: under the data directory, never in the shared store.
    assert kept_beside(tmp_path) == {"row": "PR1", "tab": "details"}

    again = DocketWindow(base, tmp_path)
    guard = offline(again)
    try:
        again.show()
        qt.processEvents()
        answered = reopened(again, monkeypatch)
        assert wait_for(lambda: answered)
        assert again.row == "PR1" and again.tab() == "details" and again.current == "details:PR1"
        assert list(again.panes) == ["details:PR1"]           # PR2's panes went with the last run, as they always have
        assert not again.beside.isHidden() and not again.list.isHidden()
        # The divider, once the window has laid itself out: the panels come beside the list a moment before Qt places it.
        assert (again.width(), again.height()) == (700, 500) and wait_for(lambda: again.splitter.sizes() == kept_sizes)
        assert again._told_panels == ["details"]              # the list was told, so its row is marked and selected
        assert has_keyboard(again, again.list)                # the keyboard starts in the list, as it always has
        assert wait_for(lambda: again.reason.text() == "Waiting on the author.")      # and the strip says where it stands

        # Its Claude panel in front, the list put away: the review's terminal is back, by the server's word on which
        # review it has, and not the offer to start one. The list is on show, with the divider where it was.
        again.show_row("PR1", "claude")
        again.list.setFocus()
        again.toggle_list(False)
        again.close()
    finally:
        again.release()
        del guard
    assert kept_beside(tmp_path) == {"row": "PR1", "tab": "claude"}

    third = DocketWindow(base, tmp_path)
    guard = offline(third)
    try:
        third.show()
        qt.processEvents()
        answered = reopened(third, monkeypatch)
        assert wait_for(lambda: answered)
        assert third.review["PR1"] == SESSION and third.current == CLAUDE and "claude-start:PR1" not in third.panes
        assert third.view().url().toString() == f"{base}/session/{SESSION}/terminal?pr=PR1"
        assert not third.list.isHidden() and third.list_toggle.isChecked() and wait_for(lambda: third.splitter.sizes() == kept_sizes)
        assert has_keyboard(third, third.list)                # not taken by the terminal: you did not ask for it now
    finally:
        third.close()
        third.release()
        del guard


@needs_qt
def test_last_times_github_panel_starts_on_github_when_the_server_says_where_it_is(qt, tmp_path, listening, monkeypatch):
    from review_docket.desktop import DocketWindow

    pull = "https://github.com/openedx/openedx-core/pull/1"
    last_time(tmp_path, row="PR1", tab="github")
    window = DocketWindow(f"http://127.0.0.1:{listening({**standing(), 'github': pull})}", tmp_path)
    guard = offline(window)
    try:
        answered = reopened(window, monkeypatch)
        assert wait_for(lambda: answered)
        assert window.current == "github:PR1" and window.panes["github:PR1"].page().requestedUrl().toString() == pull
    finally:
        window.release()
        del guard


@needs_qt
def test_the_window_opens_with_the_list_alone_when_last_times_pull_request_has_left_the_list(qt, tmp_path, listening, monkeypatch):
    from review_docket.desktop import DocketWindow

    # Merged or closed since: the server says it is not on the list.
    last_time(tmp_path, row="PR1", tab="claude")
    gone = DocketWindow(f"http://127.0.0.1:{listening({'tracked': False}, 404)}", tmp_path)
    try:
        gone.show()
        qt.processEvents()
        answered = reopened(gone, monkeypatch)
        assert wait_for(lambda: answered)
        assert gone.beside.isHidden() and not gone.list.isHidden() and gone.row is None and gone.panes == {}
        gone.close()
    finally:
        gone.release()
    assert kept_beside(tmp_path) is None              # and so it is forgotten: the next time, the list alone as well

    # A server that does not answer as it should, or at all: the list alone too.
    for base in (f"http://127.0.0.1:{listening({'hello': 'world'})}", BASE):
        last_time(tmp_path, row="PR1", tab="github")
        window = DocketWindow(base, tmp_path)
        try:
            window.show()
            answered = reopened(window, monkeypatch)
            assert wait_for(lambda answered=answered: answered)
            assert window.beside.isHidden() and window.row is None and window.panes == {}
        finally:
            window.release()


@needs_qt
def test_nothing_is_opened_again_the_first_time_or_over_what_you_chose_first(qt, tmp_path, listening, monkeypatch):
    from review_docket.desktop import DocketWindow

    base = f"http://127.0.0.1:{listening(standing())}"
    # The first time the window opens there is nothing to open again, and the server is not asked.
    first = DocketWindow(base, tmp_path)
    try:
        asked = []
        monkeypatch.setattr(first.network, "get", asked.append)
        first.show()
        first.reopen()
        assert asked == [] and first.beside.isHidden() and first.row is None
        first.close()                                   # with nothing beside the list, nothing is written down for next time
    finally:
        first.release()
    assert kept_beside(tmp_path) is None

    # A pull request you open before the server answers stays on show.
    last_time(tmp_path, row="PR1", tab="claude")
    window = DocketWindow(base, tmp_path)
    guard = offline(window)
    try:
        window.show()
        answered = reopened(window, monkeypatch)
        window.show_row("PR2", "details")
        assert wait_for(lambda: answered)
        assert window.row == "PR2" and window.tab() == "details" and "PR1" not in window.review
        assert not any(view.property("row") == "PR1" for view in window.panes.values())
    finally:
        window.release()
        del guard

    # The window closed before the server answered: the one from last time is still the one to open next time.
    last_time(tmp_path, row="PR1", tab="claude")
    window = DocketWindow(base, tmp_path)
    try:
        window.show()
        window.close()
    finally:
        window.release()
    assert kept_beside(tmp_path) == {"row": "PR1", "tab": "claude"}

    # A page that is no pull request's own is not opened again.
    window = DocketWindow(base, tmp_path)
    guard = offline(window)
    try:
        window.show()
        window.show_other("https://example.invalid/docs")
        window.close()
    finally:
        window.release()
        del guard
    assert kept_beside(tmp_path) is None


@needs_qt
def test_what_was_written_down_about_last_times_pull_request_is_taken_only_if_it_makes_sense(qt):
    from review_docket.desktop import _kept_beside

    assert _kept_beside({}) is None
    assert _kept_beside({"beside": {"row": "PR1", "tab": "claude"}}) == ("PR1", "claude")
    # A panel that is not one of today's is taken for the first.
    assert _kept_beside({"beside": {"row": "PR1", "tab": "wiki"}}) == ("PR1", "github")
    assert _kept_beside({"beside": {"row": "PR1", "tab": ["claude"]}}) == ("PR1", "github")
    assert _kept_beside({"beside": {"row": "PR1"}}) == ("PR1", "github")
    for damaged in ("PR1", ["PR1"], {"row": 5}, {"row": ""}, {"row": "P" * 301}, {"tab": "claude"}, None):
        assert _kept_beside({"beside": damaged}) is None, damaged


@needs_qt
def test_the_lists_button_is_a_sidebar_toggle_that_says_what_it_will_do_and_f9_works_it(qt, tmp_path):
    window = a_shown_window(qt, tmp_path)
    try:
        window.show_row("PR1")
        button = window.list_toggle
        assert button.text() == "" and not button.icon().pixmap(18, 18).isNull()        # a picture, not a word
        assert button.isCheckable() and button.isChecked() and button.accessibleName() == "List"
        assert button.toolTip() == "Hide the list (F9)"
        assert [key.toString() for key in window.list_key.shortcuts()] == ["F9"]
        window.list_key.trigger()                                                      # the key, pressed
        qt.processEvents()
        assert window.list.isHidden() and not button.isChecked() and button.toolTip() == "Show the list (F9)"
        window.list_key.trigger()
        qt.processEvents()
        assert not window.list.isHidden() and button.isChecked() and button.toolTip() == "Hide the list (F9)"
    finally:
        window.close()
        window.release()


@needs_qt
def test_the_strips_keys_are_not_taken_from_a_terminal_or_the_details(qt, tmp_path):
    """In a terminal every key is Claude Code's. The details have nothing to go back to; Ctrl+W still puts the panels away."""
    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.learn("PR1", SESSION)
        window.show_row("PR1")
        window.show_row("PR1", "details")
        window.show_row("PR1", "claude")            # all three tabs of one place, the keyboard in the terminal
        qt.processEvents()
        assert has_keyboard(window, window.panes[CLAUDE])
        keys = (window.back, window.forward, window.reload, window.home, window.close_action)

        def shortcuts():
            return [[key.toString() for key in action.shortcuts()] for action in keys]

        assert shortcuts() == [[], [], [], [], []]       # Ctrl+R too: it is Claude Code's search of what you typed before
        assert all(action.isEnabled() for action in (window.reload, window.home))   # the buttons still work

        window.show_row("PR1", "details")            # in front of the terminal, which lets the keyboard go to it
        qt.processEvents()
        assert has_keyboard(window, window.panes["details:PR1"])
        assert shortcuts() == [[], [], [], [], ["Ctrl+W"]]
        window.list.setFocus()
        qt.processEvents()
        assert shortcuts() == [["Alt+Left"], ["Alt+Right"], ["F5", "Ctrl+R"], ["Alt+Home"], ["Ctrl+W"]]
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_mac_has_its_own_keys_for_what_its_option_arrows_and_f_keys_cannot_do(qt, monkeypatch):
    """A Mac's Option arrows move a word at a time and its F keys need fn: those commands go by Safari's and Finder's
    keys there. The rest are the same keys by name, as Qt's Ctrl is a Mac's Command key."""
    from review_docket import desktop

    def keys():
        return {command: [key.toString() for key in desktop.keys_for(command)] for command in desktop.LINUX_KEYS}

    linux = keys()
    assert linux == {
        "back": ["Alt+Left"], "forward": ["Alt+Right"], "reload": ["F5", "Ctrl+R"], "home": ["Alt+Home"],
        "close": ["Ctrl+W"], "find": ["Ctrl+F"], "address": ["Ctrl+L"], "list": ["F9"],
        "zoom in": ["Ctrl++", "Ctrl+="], "zoom out": ["Ctrl+-"], "actual size": ["Ctrl+0"],
    }
    monkeypatch.setattr(desktop, "MAC", True)
    assert {command: names for command, names in keys().items() if names != linux[command]} == {
        "back": ["Ctrl+["], "forward": ["Ctrl+]"], "reload": ["Ctrl+R"], "home": ["Ctrl+Shift+H"], "list": ["Meta+Ctrl+S"],
    }


@needs_qt
def test_on_a_mac_the_strip_names_its_keys_as_a_mac_draws_them(on_a_mac, tmp_path):
    from PySide6.QtGui import QKeySequence

    def drawn(keys: str) -> str:
        return QKeySequence(keys).toString(QKeySequence.SequenceFormat.NativeText)       # ⌘[ on a Mac

    window = a_window(tmp_path)
    try:
        assert window.back.toolTip() == f"Back ({drawn('Ctrl+[')})"
        assert window.reload.toolTip() == f"Reload ({drawn('Ctrl+R')})"
        assert window.home.toolTip() == f"Back to this pull request's own page ({drawn('Ctrl+Shift+H')})"
        assert window.list_toggle.toolTip() == f"Hide the list ({drawn('Ctrl+Meta+S')})"
    finally:
        window.close()
        window.release()


@needs_qt
def test_on_a_mac_a_terminal_is_as_the_details_are_and_command_w_still_closes(on_a_mac, tmp_path):
    """A terminal has no use for the Command key, whose keys the window's are on a Mac: its Control keys are Claude Code's."""
    qt = on_a_mac
    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.learn("PR1", SESSION)
        window.show_row("PR1")
        window.show_row("PR1", "details")
        window.show_row("PR1", "claude")
        qt.processEvents()
        assert has_keyboard(window, window.panes[CLAUDE])
        keys = (window.back, window.forward, window.reload, window.home, window.close_action)

        def shortcuts():
            return [[key.toString() for key in action.shortcuts()] for action in keys]

        assert shortcuts() == [[], [], [], [], ["Ctrl+W"]]
        window.list.setFocus()
        qt.processEvents()
        assert shortcuts() == [["Ctrl+["], ["Ctrl+]"], ["Ctrl+R"], ["Ctrl+Shift+H"], ["Ctrl+W"]]
    finally:
        window.close()
        window.release()


@needs_qt
def test_only_a_mac_has_a_menu_bar_and_its_items_are_the_windows_own_commands(qt, tmp_path, monkeypatch):
    from PySide6.QtGui import QAction

    from review_docket import desktop

    linux = a_window(tmp_path / "linux")
    try:
        assert linux.menuWidget() is None                  # the list and its panels, edge to edge
    finally:
        linux.close()
        linux.release()

    monkeypatch.setattr(desktop, "MAC", True)
    window = a_window(tmp_path / "mac")
    try:
        menus = {action.text(): action.menu() for action in window.menuBar().actions()}
        assert list(menus) == ["File", "Edit", "View", "Go", "Window", "Help"]

        def items(menu: str) -> list[str]:
            return [action.text() for action in menus[menu].actions() if not action.isSeparator()]

        # Settings is moved to the app's menu on a Mac, as About is; here, with no Mac's menu bar, it stays put.
        assert items("File") == ["Open Location…", "Open in Browser", "Close Panels", "Settings…"]
        assert items("Edit") == [
            "Undo", "Redo", "Cut", "Copy", "Paste", "Select All", "Find…", "Find Next", "Find Previous", "Use Selection for Find",
        ]
        assert items("View") == ["Hide List", "Reload Page", "Actual Size", "Zoom In", "Zoom Out"]
        assert items("Go") == ["Back", "Forward", "Home"]
        assert items("Window") == ["Minimize", "Zoom"]
        assert items("Help") == ["Review Docket Help", "About Review Docket"]
        # An item is the command its key and its button are, and so greyed with them: there is no GitHub page yet.
        assert menus["Go"].actions()[0] is window.back and not window.back.isEnabled()
        assert [key.toString() for key in window.edits["copy"].shortcuts()] == ["Ctrl+C"]
        assert menus["Help"].actions()[-1].menuRole() == QAction.MenuRole.AboutRole      # Qt moves it to the app's menu
        window.list_key.setText("anything")
        window._refresh_list_toggle()
        assert window.list_key.text() == "Hide List"
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_macs_edit_menu_works_in_a_box_of_the_windows_own_and_in_a_page(on_a_mac, tmp_path):
    """While you type in a page or a box, it keeps the keys it edits with; from the rest of a page, or from the
    menu, the command is done wherever the keyboard is."""
    qt = on_a_mac
    window = a_window(tmp_path)
    clipboard = qt.clipboard()
    try:
        window.show()
        window.activateWindow()
        window.show_row("PR1")                     # the GitHub panel, and its address, are only there beside a pull request
        pane = window.panes["github:PR1"]
        finished = []
        pane.loadFinished.connect(finished.append)
        assert wait_for(lambda: finished)
        address = window.address
        address.setFocus()
        qt.processEvents()
        assert has_keyboard(window, address) and address.text()
        address.deselect()
        window.edits["select all"].trigger()
        assert address.selectedText() == address.text()
        clipboard.clear()
        window.edits["copy"].trigger()
        assert clipboard.text() == address.text()

        loaded = []
        window.list.loadFinished.connect(loaded.append)
        window.list.setHtml("<p>words to pick out</p>")
        assert wait_for(lambda: loaded and window.list.focusProxy() is not None)
        window.list.setFocus()
        qt.processEvents()
        assert has_keyboard(window, window.list)
        window.edits["select all"].trigger()
        assert wait_for(lambda: window.list.selectedText() == "words to pick out")
        clipboard.clear()
        window.edits["copy"].trigger()
        assert wait_for(lambda: clipboard.text() == "words to pick out")
    finally:
        window.close()
        window.release()


@needs_qt
def test_on_a_mac_settings_opens_the_configuration_file_in_its_text_editor(on_a_mac, tmp_path, monkeypatch):
    from PySide6.QtGui import QAction

    from review_docket import desktop

    started = []
    monkeypatch.setattr(desktop, "QProcess", types.SimpleNamespace(startDetached=lambda *command: started.append(command)))
    config = tmp_path / "config.toml"
    window = a_window(tmp_path, config_path=config)
    try:
        settings = window.settings_action
        assert settings.menuRole() == QAction.MenuRole.PreferencesRole and settings.isEnabled()
        assert [key.toString() for key in settings.shortcuts()] == ["Ctrl+,"]          # ⌘, as every Mac app has it
        settings.trigger()
        assert started == [("open", ["-t", str(config)])]
    finally:
        window.close()
        window.release()
    unknown = a_window(tmp_path / "unknown")
    try:
        assert not unknown.settings_action.isEnabled()                    # no file to open
    finally:
        unknown.close()
        unknown.release()


@needs_qt
def test_a_macs_accent_stands_in_for_the_pages_indigo_as_far_as_words_in_it_can_be_read():
    from PySide6.QtGui import QColor

    from review_docket.desktop import PAGE_GROUNDS, READABLE, _contrast, accent_highlights

    # A Mac's accents: blue, purple, pink, red, orange, yellow, green and graphite.
    for accent in ("#007aff", "#a550a7", "#f74f9e", "#ff5257", "#f7821b", "#ffc600", "#62ba46", "#8c8c8c"):
        highlights = accent_highlights(QColor(accent))
        assert highlights["accent"] == accent
        for scheme, grounds in PAGE_GROUNDS.items():
            colour = QColor(highlights[scheme])
            assert all(_contrast(colour, QColor(ground)) >= READABLE for ground in grounds), (accent, scheme)
            if QColor(accent).hsvSaturation() > 40:
                assert abs(colour.hsvHue() - QColor(accent).hsvHue()) <= 6, (accent, scheme)      # the same colour, darker or lighter
    # One that already reads is left as it is: yellow on the dark pages.
    assert accent_highlights(QColor("#ffc600"))["dark"] == "#ffc600"


@needs_qt
def test_on_a_mac_the_apps_own_pages_and_the_claude_tabs_mark_take_the_accent(on_a_mac, tmp_path):
    from PySide6.QtGui import QPalette

    from review_docket import desktop

    qt = on_a_mac
    window = a_window(tmp_path)
    try:
        accents = desktop.accent_highlights(qt.palette().color(QPalette.ColorRole.Accent))
        assert window._mark_colours["for_you"] == accents and window._highlight == accents["accent"]
        window.show_row("PR1")
        window.show_row("PR1", "details")
        qt.processEvents()

        def accented(view) -> bool:
            return bool(view.page().scripts().find("review-docket-accent"))

        assert accented(window.list) and accented(window.panes["details:PR1"])
        assert not accented(window.panes["github:PR1"])                      # GitHub's page is GitHub's
    finally:
        window.close()
        window.release()


@needs_qt
def test_the_accents_style_sheet_is_laid_over_a_page_before_anything_is_drawn(qt, listening):
    from PySide6.QtCore import QUrl
    from PySide6.QtWebEngineCore import QWebEnginePage
    from PySide6.QtWebEngineWidgets import QWebEngineView

    from review_docket import desktop

    view = QWebEngineView()
    page = QWebEnginePage(view)
    page.scripts().insert(desktop.accent_sheet({"accent": "#007aff", "light": "#0066d6", "dark": "#2e92ff"}))
    view.setPage(page)
    loaded = []
    view.loadFinished.connect(loaded.append)
    view.load(QUrl(f"http://127.0.0.1:{listening({})}/"))           # a page from a server, as the app's are
    try:
        assert wait_for(lambda: loaded)
        iris = run_script(view, "getComputedStyle(document.documentElement).getPropertyValue('--iris').trim()")
        assert iris in ("#0066d6", "#2e92ff")
    finally:
        view.deleteLater()


@needs_qt
def test_elsewhere_the_pages_keep_their_indigo_and_the_window_the_desktops_highlight(qt, tmp_path):
    from review_docket import desktop

    window = a_window(tmp_path)
    try:
        assert window._mark_colours is desktop.MARK_COLORS and window._highlight == "palette(highlight)"
        assert not window.list.page().scripts().find("review-docket-accent")
    finally:
        window.close()
        window.release()


@needs_qt
def test_on_a_mac_the_title_bar_has_the_list_bars_colour_and_the_dividers_are_lines(qt, tmp_path, monkeypatch):
    import PySide6QtAds as ads
    from PySide6.QtCore import Qt

    from review_docket import desktop

    bar = json.dumps({"height": 51, "background": "rgb(26, 31, 38)", "rule": "rgb(53, 63, 76)", "ink": "rgb(231, 236, 242)"})
    linux = a_window(tmp_path / "linux")
    try:
        assert not linux.windowFlags() & Qt.WindowType.NoTitleBarBackgroundHint
        linux._list_bar_said(bar)
        assert linux._title_band is None and linux.splitter.handleWidth() != 1
    finally:
        linux.close()
        linux.release()

    monkeypatch.setattr(desktop, "MAC", True)
    window = a_window(tmp_path / "mac")
    try:
        assert window.windowFlags() & Qt.WindowType.NoTitleBarBackgroundHint
        window._list_bar_said(bar)
        assert window._title_band.name() == "#1a1f26"
        assert window.splitter.handleWidth() == 1
        window.show_row("PR1")
        qt.processEvents()
        assert all(splitter.handleWidth() == 1 for splitter in window.dock_manager.findChildren(ads.CDockSplitter))
    finally:
        window.close()
        window.release()


@needs_qt
def test_on_a_mac_the_tabs_of_a_place_are_drawn_as_safaris(qt, tmp_path, monkeypatch):
    """They share their bar's width, the one in front a pill, with a line between the others: none beside the one in front."""
    from review_docket import desktop

    linux = a_window(tmp_path / "linux")
    try:
        linux.show_row("PR1")
        qt.processEvents()
        assert all(linux.docks[panel].tabWidget().property("divided") is None for panel in desktop.PANELS)
        assert "divided" not in linux.dock_manager.styleSheet()
    finally:
        linux.close()
        linux.release()

    monkeypatch.setattr(desktop, "MAC", True)
    window = a_window(tmp_path / "mac")
    try:
        window.resize(1400, 800)
        window.show()
        window.show_row("PR1")
        qt.processEvents()
        tabs = [window.docks[panel].tabWidget() for panel in desktop.PANELS]
        bar = window.docks["github"].dockAreaWidget().titleBar().tabBar()
        widths = [tab.width() for tab in tabs]
        assert max(widths) - min(widths) <= 1 and sum(widths) > bar.width() * 0.9          # all of the bar, evenly

        def lines():
            return [tab.property("divided") for tab in tabs]

        assert lines() == ["false", "true", "true", "false"]          # GitHub in front: no line after it, nor after the last
        window.docks["details"].setAsCurrentTab()
        qt.processEvents()
        assert lines() == ["true", "false", "false", "false"]
        window.docks["notes"].toggleView(False)                      # a tab that goes: the one before it is the last now
        window._place_tabs()
        assert lines()[:3] == ["true", "false", "false"]
        sheet = window.dock_manager.styleSheet().split(desktop.OWN_STYLE)[-1]
        assert 'divided="false"' in sheet and ":hover" in sheet and "font-weight: normal" in sheet
        window.reset_arrangement()                                   # ADS lays the bar out anew: the tabs still fill it
        qt.processEvents()
        bar = window.docks["github"].dockAreaWidget().titleBar().tabBar()
        assert sum(window.docks[panel].tabWidget().width() for panel in desktop.PANELS) > bar.width() * 0.9
    finally:
        window.close()
        window.release()


@needs_qt
def test_on_a_mac_a_hairline_parts_the_strip_from_the_page_and_the_loading_line_lies_over_it(qt, tmp_path, monkeypatch):
    """No band of the theme's "dark", which a Mac has as a light grey, between the GitHub panel's strip and its page."""
    from review_docket import desktop

    linux = a_window(tmp_path / "linux")
    try:
        assert linux.rule is None and linux.bar.styleSheet() == ""
        panel = linux.bar.parentWidget().layout()
        assert panel.indexOf(linux.progress) == 1 and linux.progress.height() == 3      # a line of its own, as it was
        assert "ads--CDockWidget {" not in linux.dock_manager.styleSheet().split(desktop.OWN_STYLE)[-1]
    finally:
        linux.close()
        linux.release()

    monkeypatch.setattr(desktop, "MAC", True)
    window = a_window(tmp_path / "mac")
    try:
        window.resize(1400, 800)
        window.show()
        window.show_row("PR1")
        qt.processEvents()
        layout = window.bar.parentWidget().layout()
        assert layout.indexOf(window.progress) == -1 and layout.indexOf(window.rule) == 1 and window.rule.height() == 1
        assert window.rule.styleSheet() == f"background: {desktop._hairline().name()};"
        assert "border: 0" in window.bar.styleSheet()                    # no line of Qt's own along the strip's foot
        page = window.stacks["github"].geometry()
        line = window.progress.geometry()
        assert (line.x(), line.y(), line.width(), line.height()) == (page.x(), page.y() - 1, page.width(), 2)
        panels = window.dock_manager.styleSheet().split(desktop.OWN_STYLE)[-1]
        assert f"ads--CDockWidget {{ background: {qt.palette().color(qt.palette().ColorRole.Window).name()};" in panels
    finally:
        window.close()
        window.release()


@needs_qt
def test_on_a_mac_the_strip_is_safaris_size_and_its_address_leaves_out_https_until_you_are_in_it(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    linux = a_window(tmp_path / "linux")
    try:
        linux.show()
        linux.show_row("PR1")
        qt.processEvents()
        assert linux.bar.iconSize().width() == 20 and "min-height: 26px" in linux.address.styleSheet()
        linux.address.show_address("https://github.com/openedx/openedx-core/pull/1")
        assert linux.address.text() == "https://github.com/openedx/openedx-core/pull/1"
        assert not linux.outside.icon().isNull()                             # a picture of our own: see _browsing
    finally:
        linux.close()
        linux.release()

    monkeypatch.setattr(desktop, "MAC", True)
    window = a_window(tmp_path / "mac")
    try:
        window.show()
        window.activateWindow()
        window.show_row("PR1")
        qt.processEvents()
        assert window.bar.iconSize().width() == 16 and "min-height: 24px" in window.address.styleSheet()
        address = window.address
        whole = "https://github.com/openedx/openedx-core/pull/1"
        window.list.setFocus()
        qt.processEvents()
        address.show_address(whole)
        assert address.text() == "github.com/openedx/openedx-core/pull/1" and address.toolTip() == whole
        window.edit_address()                                                # ⌘L: the whole of it, picked out to type over
        qt.processEvents()
        assert address.hasFocus() and address.text() == whole and address.selectedText() == whole
        window.list.setFocus()
        qt.processEvents()
        assert address.text() == "github.com/openedx/openedx-core/pull/1"
        # Open in Browser is a picture, the Mac's own where Qt has it (see _symbols), with its words in its tooltip and
        # the File menu.
        assert not window.outside.icon().isNull() and window.outside.text() == "Open in Browser"
    finally:
        window.close()
        window.release()


@needs_qt
def test_on_a_mac_command_g_finds_again_and_command_e_looks_for_what_is_picked_out(on_a_mac, tmp_path):
    qt = on_a_mac
    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.show_row("PR1")
        pane = window.panes["github:PR1"]
        assert wait_for(lambda: pane.focusProxy() is not None)
        pane.setFocus()
        qt.processEvents()
        keys = {action.text(): [key.toString() for key in action.shortcuts()] for action in window._finding_again}
        assert keys == {"Find Next": ["Ctrl+G"], "Find Previous": ["Ctrl+Shift+G"], "Use Selection for Find": ["Ctrl+E"]}
        assert all(action.shortcuts() for action in window._finding_again)            # the GitHub panel has the keyboard
        window.list.setFocus()
        qt.processEvents()
        assert not any(action.shortcuts() for action in window._finding_again)        # as Find's, only there

        finder = window.finder
        found = []
        finder.find = lambda backward=False: found.append(backward)
        window.find_again()                                   # nothing looked for yet: the box opens, to type in
        assert not finder.isHidden() and finder.view is pane and found == []
        finder.field.setText("words")
        found.clear()
        window.find_again()
        window.find_again(backward=True)
        assert found == [False, True]
        finder.close_find()
        found.clear()
        window.find_again()                                   # closed: it opens again, and looks for its words afresh
        assert not finder.isHidden() and found == [False]

        pane.selectedText = lambda: "  picked out  "
        window.use_selection_for_find()
        assert finder.field.text() == "picked out"
    finally:
        window.close()
        window.release()


@needs_qt
def test_on_a_mac_a_swipe_goes_back_or_forward_in_a_github_pane_and_nowhere_else(qt, tmp_path, monkeypatch):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QNativeGestureEvent, QPointingDevice
    from PySide6.QtWidgets import QApplication

    from review_docket import desktop

    def swipe(view, angle: float) -> None:
        drawn = view.focusProxy()
        point = QPointF(40, 40)
        event = QNativeGestureEvent(
            Qt.NativeGestureType.SwipeNativeGesture, QPointingDevice.primaryPointingDevice(), 3, point, point,
            drawn.mapToGlobal(point), angle, QPointF(),
        )
        QApplication.sendEvent(drawn, event)

    for mac in (False, True):
        monkeypatch.setattr(desktop, "MAC", mac)
        window = a_window(tmp_path / str(mac))
        try:
            window.show()
            window.show_row("PR1")
            window.show_row("PR1", "details")
            went = []
            for key in ("github:PR1", "details:PR1"):
                pane = window.panes[key]
                assert wait_for(lambda pane=pane: pane.focusProxy() is not None)
                pane.back = lambda key=key, went=went: went.append((key, "back"))
                pane.forward = lambda key=key, went=went: went.append((key, "forward"))
                swipe(pane, 0.0)                     # to the right: back, as in Safari
                swipe(pane, 180.0)                   # to the left: forward
                swipe(pane, 90.0)                    # up: nothing
            assert went == ([("github:PR1", "back"), ("github:PR1", "forward")] if mac else [])
        finally:
            window.close()
            window.release()


@needs_qt
def test_on_a_mac_the_strips_pictures_are_the_macs_own_where_it_has_them(qt, monkeypatch):
    from PySide6.QtGui import QIcon

    from review_docket import desktop

    drawn = {"back": QIcon(), "binoculars": QIcon()}
    assert desktop._symbols(drawn) is drawn                       # elsewhere, the pictures as they were drawn
    monkeypatch.setattr(desktop, "MAC", True)
    mine = desktop._symbols(drawn)
    assert mine["binoculars"] is drawn["binoculars"]              # nothing of a Mac's own stands in for this one
    if QIcon.fromTheme(desktop.SYMBOLS["back"]).isNull():
        assert mine["back"] is drawn["back"]                      # Qt has no Mac's symbols here: the drawing stays
    else:
        assert mine["back"] is not drawn["back"] and not mine["back"].isNull()
    assert not desktop.app_icon().isNull()                        # the Mac's own drawing, from the .icns
    desktop.name_this_app()                                       # and naming the app, on whatever this is, harms nothing


@needs_qt
def test_ctrl_w_puts_the_panels_away_as_the_close_button_does(qt, tmp_path):
    """Pressed as you would, in the GitHub page. It closes nothing, and does not go back to the pull request shown before."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.show_row("PR1")
        window.show_row("PR2", "details")
        window.show_row("PR3")
        kept = dict(window.panes)
        pane = window.panes["github:PR3"]
        assert wait_for(lambda: pane.focusProxy() is not None)
        pane.setFocus()
        qt.processEvents()
        assert has_keyboard(window, pane) and window.close_action.isEnabled()
        QTest.keyClick(pane.focusProxy(), Qt.Key.Key_W, Qt.KeyboardModifier.ControlModifier)
        assert wait_for(lambda: window.current is None)
        assert window.row is None and window.view() is window.list and window.visible() == []
        assert window.beside.isHidden() and has_keyboard(window, window.list) and window.panes == kept
        assert not window.close_action.isEnabled() and window.address.text() == ""
        window.close_action.trigger()                 # nothing on show; harmless
        assert window.panes == kept
        # Its row brings it back as it was left.
        window.show_row("PR3")
        assert window.view() is pane
    finally:
        window.close()
        window.release()


@needs_qt
@pytest.mark.parametrize("key", ["Ctrl+R", "F5"])
def test_a_browsers_reload_keys_reload_the_github_pane_that_has_the_keyboard(qt, tmp_path, key):
    """Qt's web view has no reload key of its own: these are the strip's, pressed as you would, in the page."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.show_row("PR1")
        pane = window.panes["github:PR1"]
        finished, started = [], []
        pane.loadFinished.connect(finished.append)
        assert wait_for(lambda: finished and pane.focusProxy() is not None)
        pane.loadStarted.connect(lambda: started.append(True))
        pane.setFocus()
        qt.processEvents()
        assert has_keyboard(window, pane)
        pressed = {"Ctrl+R": (Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier), "F5": (Qt.Key.Key_F5, Qt.KeyboardModifier.NoModifier)}
        QTest.keyClick(pane.focusProxy(), *pressed[key])
        assert wait_for(lambda: started)
        assert has_keyboard(window, pane)               # it reloads where you are, and the keyboard stays there
    finally:
        window.close()
        window.release()


@needs_qt
def test_an_address_typed_in_the_github_strip_is_gone_to(qt, tmp_path):
    """The address works as Chrome's: Ctrl+L or a click picks it all out, Enter goes, Escape puts the page's own back."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    window = a_window(tmp_path)
    guard = offline(window)
    try:
        window.show()
        window.activateWindow()
        window.show_row("PR1")
        pane = window.panes["github:PR1"]
        page = pane.page()
        address = window.address
        assert wait_for(lambda: pane.focusProxy() is not None and address.text() == github("PR1"))
        pane.setFocus()
        qt.processEvents()

        # Ctrl+L takes the keyboard to the address, with all of it picked out to type over.
        QTest.keyClick(pane.focusProxy(), Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)
        assert has_keyboard(window, address) and address.selectedText() == github("PR1")
        window._refresh_bar()                                  # as when the page finishes loading: still all picked out
        assert address.selectedText() == github("PR1")
        # What you type is not overwritten by the page as it comes and goes, and Escape puts the page's own back.
        QTest.keyClicks(address, "example.invalid/elsewhere")
        window._refresh_bar()
        assert address.text() == "example.invalid/elsewhere"
        QTest.keyClick(address, Qt.Key.Key_Escape)
        assert address.text() == address.selectedText() == github("PR1") and has_keyboard(window, address)

        # Enter goes where you typed, to a secure page when you typed no scheme, and the keyboard goes to the page.
        QTest.keyClicks(address, "example.invalid/elsewhere")
        QTest.keyClick(address, Qt.Key.Key_Return)
        assert page.requestedUrl().toString() == "https://example.invalid/elsewhere"
        assert has_keyboard(window, pane) and address.text() == "https://example.invalid/elsewhere"
        assert wait_for(lambda: pane.url().toString() == "https://example.invalid/elsewhere")

        # A click into the address picks it all out; a click once the keyboard is there puts the cursor where you click.
        QTest.mouseClick(address, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, address.rect().center())
        assert has_keyboard(window, address) and address.selectedText() == address.text()
        QTest.mouseClick(address, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, address.rect().center())
        assert not address.hasSelectedText()
        # Left without Enter, what was typed gives way to the page's own address again.
        address.selectAll()
        QTest.keyClicks(address, "half typed")
        window.list.setFocus()
        assert address.text() == "https://example.invalid/elsewhere"

        # Nothing but a web page is gone to. What is not one stays as typed, to put right.
        address.setFocus()
        for typed in ("javascript:alert(1)", "file:///home", "two words"):
            address.selectAll()
            QTest.keyClicks(address, typed)
            QTest.keyClick(address, Qt.Key.Key_Return)
            assert page.requestedUrl().toString() == "https://example.invalid/elsewhere" and address.text() == typed

        # From the list, Ctrl+L is not the GitHub panel's.
        window.list.setFocus()
        qt.processEvents()
        assert window.address_action.shortcuts() == []
    finally:
        window.close()
        window.release()
        del guard


@needs_qt
def test_ctrl_f_finds_in_the_github_page_as_chrome_does(qt, tmp_path):
    """A box over the top right of the page: found as you type, which of how many, Enter and Shift+Enter, Escape to close."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.learn("PR1", SESSION)
        window.show_row("PR1", "details")
        window.show_row("PR1", "claude")
        window.show_row("PR1", "github")
        pane = window.panes["github:PR1"]
        loaded = []
        pane.loadFinished.connect(loaded.append)
        pane.setHtml("<p>apple pear</p><p>apple plum</p><p>Apple</p>")
        assert wait_for(lambda: pane.url().scheme() == "data" and loaded and loaded[-1] and pane.focusProxy() is not None)
        finder = window.finder

        # Ctrl+F is the GitHub panel's only while the keyboard is in it: not in the list, a terminal, or the details.
        def ctrl_f():
            return [key.toString() for key in window.find_action.shortcuts()]

        for elsewhere in (window.list, window.panes[CLAUDE], window.panes["details:PR1"]):
            if elsewhere is not window.list:
                window.show_row("PR1", elsewhere.property("tab"))
            elsewhere.setFocus()
            qt.processEvents()
            assert ctrl_f() == [], elsewhere.property("side")
        window.show_row("PR1", "github")
        pane.setFocus()
        qt.processEvents()
        assert ctrl_f() == ["Ctrl+F"]

        QTest.keyClick(pane.focusProxy(), Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        assert finder.isVisible() and has_keyboard(window, finder.field) and finder.view is pane
        # It floats over the top right of the page, which does not move down for it.
        page_room = window.stacks["github"].geometry()
        assert page_room.contains(finder.geometry()) and finder.geometry().right() > page_room.center().x()
        assert page_room.top() == window.progress.geometry().bottom() + 1

        # Found as you type, case not counting; Enter goes on, Shift+Enter and the up arrow go back, round the ends.
        QTest.keyClicks(finder.field, "apple")
        assert wait_for(lambda: finder.count.text() == "1/3"), finder.count.text()
        QTest.keyClick(finder.field, Qt.Key.Key_Return)
        assert wait_for(lambda: finder.count.text() == "2/3")
        QTest.keyClick(finder.field, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        assert wait_for(lambda: finder.count.text() == "1/3")
        finder.previous.click()
        assert wait_for(lambda: finder.count.text() == "3/3")
        finder.next.click()
        assert wait_for(lambda: finder.count.text() == "1/3") and has_keyboard(window, finder.field)
        QTest.keyClicks(finder.field, "s")
        assert wait_for(lambda: finder.count.text() == "0/0")
        assert not finder.next.isEnabled() and not finder.previous.isEnabled()
        finder.field.clear()
        assert finder.count.text() == ""

        # Escape closes it and gives the keyboard back to the page. Ctrl+F again has what was typed, picked out.
        QTest.keyClicks(finder.field, "plum")
        assert wait_for(lambda: finder.count.text() == "1/1")
        QTest.keyClick(finder.field, Qt.Key.Key_Escape)
        assert finder.isHidden() and finder.view is None and has_keyboard(window, pane)
        QTest.keyClick(pane.focusProxy(), Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        assert finder.isVisible() and finder.field.selectedText() == "plum"
        assert wait_for(lambda: finder.count.text() == "1/1")
        finder.closer.click()
        assert finder.isHidden() and has_keyboard(window, pane)

        # Another pane coming into the GitHub panel closes it: it was finding in the one that went.
        QTest.keyClick(pane.focusProxy(), Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        assert finder.isVisible()
        window.show_row("PR2")
        assert finder.isHidden() and finder.view is None
        # As does putting the panels away.
        window.show_row("PR1")
        window.open_find()
        assert finder.isVisible() and finder.view is window.panes["github:PR1"]
        window.close_action.trigger()
        assert finder.isHidden() and finder.view is None and window.current is None
    finally:
        window.close()
        window.release()


# -------------------------------------------------------------------- zoom


@needs_qt
def test_each_side_is_zoomed_on_its_own_and_in_the_steps_a_browser_uses(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        assert window.zoom == ALL_ZOOMS_AT_REST
        window.step_zoom(1, "list")
        window.step_zoom(1, "list")
        assert window.zoom == {**ALL_ZOOMS_AT_REST, "list": 1.25}          # two sizes up, as from 100% to 125%
        assert window.list.zoomFactor() == pytest.approx(1.25)
        assert window.view().zoomFactor() == pytest.approx(1.0)            # the other side is left alone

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
    assert window.zoom == {"list": 1.25, "github": 1.1, "claude": 1.0, "details": 1.25, "notes": 1.25}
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


def pinch(view, *steps: float) -> None:
    """Pinch over a view's page on a touchpad, in steps: each is how much bigger it makes it, 0.1 for a tenth."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QNativeGestureEvent, QPointingDevice
    from PySide6.QtWidgets import QApplication

    drawn = view.focusProxy()                       # the widget that draws the page, which is what a pinch goes to
    point = QPointF(40, 40)
    kinds = Qt.NativeGestureType
    for kind, value in ((kinds.BeginNativeGesture, 0.0), *((kinds.ZoomNativeGesture, step) for step in steps), (kinds.EndNativeGesture, 0.0)):
        event = QNativeGestureEvent(kind, QPointingDevice.primaryPointingDevice(), 2, point, point, drawn.mapToGlobal(point), value, QPointF())
        QApplication.sendEvent(drawn, event)


def run_script(view, script: str):
    """What a bit of script says on a view's page."""
    said = []
    view.page().runJavaScript(script, 0, said.append)
    assert wait_for(lambda: said)
    return said[0]


@needs_qt
def test_a_pinch_zooms_the_kind_of_page_it_is_over_and_lasts_through_the_next_load(qt, tmp_path, listening):
    """Chromium would magnify the page instead, without its zoom changing, and the page's next load would undo it:
    following a link from a Claude terminal to the GitHub panel made what you had made bigger small again."""
    from PySide6.QtCore import QUrl

    from review_docket.desktop import DocketWindow

    port = listening({})
    window = DocketWindow(f"http://127.0.0.1:{port}", tmp_path)
    window.resize(900, 600)
    window.show()
    try:
        window.show_row("PR1")
        first = window.view()
        window.show_row("PR2")
        view = window.view()
        assert wait_for(lambda: not view.page().isLoading() and view.focusProxy() is not None)

        pinch(view, 0.1, 0.1, 0.1, 0.1, 0.1)
        assert window.zoom == {**ALL_ZOOMS_AT_REST, "github": 1.61}      # bigger by a tenth five times over
        assert view.zoomFactor() == pytest.approx(1.61) and first.zoomFactor() == pytest.approx(1.61)
        assert run_script(view, "visualViewport.scale") == 1               # zoomed, not magnified
        kept = tmp_path / "desktop" / "window.json"
        assert wait_for(lambda: kept.exists() and json.loads(kept.read_text())["zoom"]["github"] == 1.61)

        # A load, here of another site, which has Qt make the view a new widget for its page, keeps it. A pinch
        # on that one zooms too, and one of many small steps adds up, though no one step changes the zoom's hundredths.
        view.setUrl(QUrl(f"http://localhost:{port}/o/r/pull/2/files"))
        assert wait_for(lambda: view.url().host() == "localhost" and not view.page().isLoading())
        assert view.zoomFactor() == pytest.approx(1.61)
        window._set_zoom("github", 1.0)
        pinch(view, *[0.002] * 100)
        assert window.zoom["github"] == 1.22                                # 1.002 to the hundredth

        # It stops at the ends of the scale, and a pinch over another kind of page zooms that kind.
        pinch(view, *[1.0] * 5)
        assert window.zoom["github"] == 5.0
        pinch(view, *[-0.5] * 5)
        assert window.zoom["github"] == 0.25
        assert wait_for(lambda: not window.list.page().isLoading() and window.list.focusProxy() is not None)
        pinch(window.list, 0.25)
        assert (window.zoom["list"], window.zoom["github"]) == (1.25, 0.25)
    finally:
        window.release()


@needs_qt
def test_the_zoom_keys_act_on_the_panel_you_are_in(qt, tmp_path):
    import PySide6QtAds as ads

    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.show_row("PR1", "details")
        window.dock_manager.addDockWidget(ads.DockWidgetArea.RightDockWidgetArea, window.docks["details"], window.docks["github"].dockAreaWidget())
        window.show_row("PR1", "github")
        window.panes["github:PR1"].setFocus()       # clicked in GitHub, beside the details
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
        window.show_row("PR1")
        pane = window.view()
        window.step_zoom(1, "github")
        window._zooming = True
        window._noticed_zoom(pane, "github", 3.0)
        window._zooming = False
        assert window.zoom["github"] == 1.1
        # A view that comes up at another size as its page loads is put back afterwards.
        window._zooming = True                      # stands in for "this change was not yours"
        pane.setZoomFactor(1.0)
        qt.processEvents()
        window._zooming = False
        assert window.zoom["github"] == 1.1
        window._apply_zoom(pane, "github")
        assert pane.zoomFactor() == pytest.approx(1.1)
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
def test_the_zoom_keys_act_on_the_list_while_it_is_alone_and_then_on_the_panel_in_front(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        assert window.zoom_side() == "list"
        window.step_zoom(1)
        assert window.zoom == {**ALL_ZOOMS_AT_REST, "list": 1.1}
        window.show_row("PR1")
        assert window.zoom_side() == "github"
        window.step_zoom(1)
        assert window.zoom == {**ALL_ZOOMS_AT_REST, "list": 1.1, "github": 1.1}
    finally:
        window.release()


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


# --------------------------------------------- one server for each data folder


def test_only_one_server_may_use_a_data_folder(tmp_path):
    """Two would each sync and have Claude read, and a pair a prompt version apart read everything, every sync."""
    config = parse_config({}, base_dir=tmp_path)
    first = cli.hold_data_lock(config, 8643)
    with pytest.raises(cli.DataInUse) as caught:
        cli.hold_data_lock(config, 8642)
    assert caught.value.port == 8643                      # where the holder serves, for the window to ask it to stop
    assert "already using" in str(caught.value) and "http://127.0.0.1:8643" in str(caught.value)

    first.close()                                   # the first server has gone
    again = cli.hold_data_lock(config, 8642)
    again.close()
    # Another configuration's data folder is another matter.
    other = cli.hold_data_lock(parse_config({"paths": {"data_dir": "other", "state_dir": "state"}}, base_dir=tmp_path), 1)
    other.close()


def test_a_second_serve_over_the_same_data_will_not_start(tmp_path, monkeypatch, capsys):
    config = parse_config({}, base_dir=tmp_path)
    held = cli.hold_data_lock(config, 8642)
    monkeypatch.setattr("review_docket.web.create_app", lambda *args, **kwargs: pytest.fail("it must not serve"))
    try:
        assert cli.run_serve(config, port=free_port(), background_sync=True) == 1
    finally:
        held.close()
    said = capsys.readouterr().err
    assert "Another Review Docket is already using" in said and "http://127.0.0.1:8642" in said


def test_the_window_asks_a_serve_on_another_port_to_make_way(tmp_path, monkeypatch, fake_window, standalone):
    """A preview server left running on 8643 kept the data folder while the window served on 8642."""
    config = parse_config({}, base_dir=tmp_path)
    elsewhere = standalone()
    held = cli.hold_data_lock(config, elsewhere)
    asked = []

    def stops(port, wait=20.0):
        asked.append(port)
        held.close()                                # as the serve lets go when it ends
        return None

    started = []
    monkeypatch.setattr(cli, "ask_to_quit", stops)
    monkeypatch.setattr(cli, "serve_in_background", fake_server(started))
    port = free_port()
    assert cli.run_app(config, port=port, background_sync=True) == 0
    assert asked == [elsewhere] and [server.port for server in started] == [port]
    assert fake_window.complaints == []


def test_the_window_will_not_open_over_data_it_cannot_have(tmp_path, monkeypatch, fake_window):
    config = parse_config({}, base_dir=tmp_path)
    monkeypatch.setattr(cli, "serve_in_background", lambda *args: pytest.fail("it must not start a second server"))
    held = cli.hold_data_lock(config, free_port())          # nothing answers there to be asked to stop
    try:
        assert cli.run_app(config, port=free_port(), background_sync=True) == 1
    finally:
        held.close()
    assert fake_window == [] and "already using" in fake_window.complaints[0]


def test_a_self_check_asks_no_server_to_make_way_for_it(tmp_path, monkeypatch, fake_window, standalone, capsys):
    config = parse_config({}, base_dir=tmp_path)
    held = cli.hold_data_lock(config, standalone())
    monkeypatch.setattr(cli, "ask_to_quit", lambda *args, **kwargs: pytest.fail("a check must stop nothing"))
    monkeypatch.setattr(cli, "serve_in_background", lambda *args: pytest.fail("it must not start a second server"))
    try:
        assert cli.run_app(config, port=free_port(), background_sync=True, check=str(tmp_path / "window.png")) == 1
    finally:
        held.close()
    assert fake_window == [] and "already using" in capsys.readouterr().err


@needs_qt
def test_an_empty_view_is_the_colour_its_page_will_be_not_white(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    monkeypatch.setattr(desktop, "_is_dark", lambda: True)
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        assert window.view().page().backgroundColor().name() == "#0d1117"      # GitHub's dark background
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
def test_the_window_follows_the_desktops_colors_when_they_come_not_only_when_the_scheme_is_said_to_change(
    qt, tmp_path, monkeypatch
):
    """On GNOME, Qt says the desktop has gone dark a moment before the window has the dark colors, which come
    with a change of palette of their own. The window is tinted again at either, once whatever said so is done."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtWidgets import QApplication

    from review_docket import desktop
    from review_docket.desktop import DocketWindow

    tinted = []
    tint_all = DocketWindow._tint_all
    monkeypatch.setattr(DocketWindow, "_tint_all", lambda self: (tinted.append(self), tint_all(self)))
    monkeypatch.setattr(desktop, "_is_dark", lambda: False)
    window = a_window(tmp_path)
    try:
        window.show_row("PR1", "details")
        qt.processEvents()
        tinted.clear()
        # The scheme is said to change while the palette is still the old one, and the new palette comes after.
        # Neither tints the window before the event that said so is done, and the two tint it once.
        QApplication.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Dark)
        monkeypatch.setattr(desktop, "_is_dark", lambda: True)
        QApplication.sendEvent(window, QEvent(QEvent.Type.PaletteChange))
        assert tinted == [] and window.view().page().backgroundColor().name() == "#eef1f5"
        assert wait_for(lambda: tinted == [window])
        assert window.view().page().backgroundColor().name() == window.list.page().backgroundColor().name() == "#1a1f26"
        # New colors alone, with nothing said of the scheme, are enough.
        monkeypatch.setattr(desktop, "_is_dark", lambda: False)
        QApplication.sendEvent(window, QEvent(QEvent.Type.PaletteChange))
        assert wait_for(lambda: tinted == [window, window])
        assert window.view().page().backgroundColor().name() == window.list.page().backgroundColor().name() == "#eef1f5"
        qt.processEvents()
        assert tinted == [window, window]           # tinting the window gives it no new colors, to tint it again

        # The pages hear of it too, without being loaded again: Qt WebEngine gives an open page the desktop's light or
        # dark only when its settings change, so one of the profile's is set again, to what it already is.
        class Settings:
            def __init__(self, real):
                self.real, self.set = real, []

            def testAttribute(self, attribute):  # noqa: N802 (Qt's naming)
                return self.real.testAttribute(attribute)

            def setAttribute(self, attribute, on):  # noqa: N802
                self.set.append((attribute, on))

        profile = window.profile
        settings = Settings(profile.settings())
        monkeypatch.setattr(window, "profile", types.SimpleNamespace(settings=lambda: settings))
        window._tint_all()
        monkeypatch.setattr(window, "profile", profile)
        assert len(settings.set) == 1 and settings.set[0][1] == profile.settings().testAttribute(settings.set[0][0])
    finally:
        window.release()
    # Once the window has let go of its pages, it no longer hears of the scheme, and new colors have nothing to tint.
    tinted.clear()
    QApplication.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Light)
    qt.processEvents()
    assert tinted == []
    QApplication.sendEvent(window, QEvent(QEvent.Type.PaletteChange))
    assert wait_for(lambda: tinted == [window])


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
        window.put_panels_away()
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
        return max(abs(x - y) for x, y in zip(pixels(a), pixels(b), strict=True))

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
TERMINAL = f"{BASE}/session/{SESSION}/terminal?pr=PR1"        # the session, as PR1's: a session can be on several
CLAUDE = f"claude:{SESSION}"


@needs_qt
def test_a_claude_panel_with_no_review_offers_to_start_one_and_gives_way_to_the_review(qt, tmp_path):
    from review_docket.desktop import START, AppPage

    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        # In front with no review, it shows this app's page that offers to start one or connect a session.
        window.show_row("PR1", "claude")
        offer = window.view()
        assert on_show(window) == ALL and window.tab() == "claude" and window.current == f"{START}PR1"
        assert isinstance(offer.page(), AppPage) and offer.page().requestedUrl().toString() == f"{BASE}/pr/PR1/claude"
        assert window.side() == "details" and window.stacks["claude"].currentWidget() is offer    # an app page, in Claude's place

        # The list sees the row gain a review, and says so. The terminal takes the offer's place.
        window.learn("PR1", SESSION)
        assert window.current == CLAUDE and f"{START}PR1" not in window.panes and window.view() is not offer
        assert window.view().page().requestedUrl().toString() == TERMINAL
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
        assert on_show(window) == ALL
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_claude_panel_whose_last_session_is_taken_off_offers_to_start_one_again(qt, tmp_path):
    from PySide6.QtTest import QTest
    from shiboken6 import isValid

    from review_docket.desktop import START

    window = a_shown_window(qt, tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        terminal = window.view()
        assert window.current == CLAUDE
        told = []
        window.list.page().runJavaScript = lambda script, *rest: told.append(script)
        # Its menu took the session off PR1's list, which has none left. Its page says so, and the panel goes back
        # to what it showed at first: the offer to start or connect one.
        assert not asking(terminal.page(), qt)("row", id="PR1", tab="claude", session="")
        assert window.current == f"{START}PR1" and "PR1" not in window.review and window.tab() == "claude"
        assert window.stacks["claude"].currentWidget() is window.view()
        assert window.view().page().requestedUrl().toString() == f"{BASE}/pr/PR1/claude"
        # Nothing of the session is kept behind it: its pane is closed, and the list hears that its terminal is not open here.
        assert CLAUDE not in window.panes
        QTest.qWait(50)                                  # closed for good once the event loop turns
        assert not isValid(terminal)
        said = [json.loads(script.split("window.reviewDocketPanes(", 1)[1][:-1]) for script in told if "reviewDocketPanes(" in script]
        assert said[-1]["terminals"] == [] and said[-1]["review"] is None and said[-1]["row"] == "PR1"
        assert any("reviewDocketChanged" in script for script in told)
        # Back to the pull request later, the offer is what its Claude panel has.
        window.show_row("PR2")
        window.show_row("PR1", "claude")
        assert window.current == f"{START}PR1"

        # A pane that has moved on to another pull request that has the session is that one's, and stays.
        window.learn("PR2", SESSION)
        window.show_row("PR2", "claude")
        window.review["PR1"] = SESSION
        assert not asking(window.panes[f"{START}PR1"].page(), qt)("row", id="PR1", tab="claude", session="")
        assert window.panes[CLAUDE].property("row") == "PR2" and window.current == f"{START}PR1"
    finally:
        window.close()
        window.release()


def a_list_with(window, qt, row_session: str) -> None:
    """Give the window a list of one row, PR1, whose Claude tab has `row_session`, run by the list's own script."""
    from pathlib import Path

    from PySide6.QtCore import QUrl
    from PySide6.QtTest import QTest

    script = (Path(__file__).parent.parent / "src" / "review_docket" / "static" / "app.js").read_text()
    loaded = []
    window.list.loadFinished.connect(loaded.append)
    window.list.page().setHtml(
        f'<!doctype html><main id="board"><article class="row" data-id="PR1" data-tab-session="{row_session}"></article>'
        f"</main><script>window.reviewDocketDesktop = true;</script><script>{script}</script>",
        QUrl(f"{BASE}/"),
    )
    for _ in range(250):
        if loaded:
            break
        QTest.qWait(20)
    qt.processEvents()


@needs_qt
def test_the_list_does_not_bring_back_a_session_just_taken_off_before_it_has_caught_up(qt, tmp_path):
    """Its row still has the session until the list is drawn again. Told so then, the window showed the session's
    terminal again, whose page could only say "That session is not in the list any more"."""
    from PySide6.QtTest import QTest

    from review_docket.desktop import START

    window = a_shown_window(qt, tmp_path)
    try:
        a_list_with(window, qt, SESSION)
        told = []
        learn = window.learn
        window.learn = lambda row, session: (told.append(session), learn(row, session))[1]
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        told.clear()
        # The session's menu took it off PR1's list, which has none left, and its page says so.
        assert not asking(window.view().page(), qt)("row", id="PR1", tab="claude", session="")
        QTest.qWait(300)
        window.show_row("PR1", "details")
        window.show_row("PR1", "claude")             # and back to the Claude tab
        QTest.qWait(300)
        assert told == []                            # the list said nothing of the session
        assert window.current == f"{START}PR1" and "PR1" not in window.review
        # Once the list is drawn again, what its row says is news, and the window hears it.
        window.list.page().runJavaScript(f'document.querySelector(".row").dataset.tabSession = "{NEWER}"')
        qt.processEvents()
        window._tell_list()
        QTest.qWait(300)
        assert told == [NEWER] and window.review["PR1"] == NEWER and window.current == f"claude:{NEWER}"
    finally:
        window.close()
        window.release()


@needs_qt
def test_the_window_does_not_take_the_lists_word_for_a_session_a_claude_panel_took_off(qt, tmp_path):
    from review_docket.desktop import START

    window = a_window(tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        assert not asking(window.view().page(), qt)("row", id="PR1", tab="claude", session="")
        # The list, not yet drawn again, says the pull request still has it: that does not bring it back.
        window.learn("PR1", SESSION)
        assert window.current == f"{START}PR1" and "PR1" not in window.review
        # Another session the list says it has, it does have.
        window.learn("PR1", NEWER)
        assert window.current == f"claude:{NEWER}"
        # And one a Claude panel connects again is shown, and is the list's to name again from then on.
        assert not asking(window.view().page(), qt)("row", id="PR1", tab="claude", session=SESSION)
        assert window.current == CLAUDE and "PR1" not in window.taken_off
    finally:
        window.release()


@needs_qt
def test_a_claude_panel_is_a_terminal_beside_github_started_only_once_it_is_seen(qt, tmp_path):
    from review_docket.desktop import AppPage, GitHubPage

    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        window.learn("PR1", SESSION)
        gh = window.view()
        # The review is known, but its tab is behind GitHub's: no terminal is started for a tab nobody looks at.
        assert window.tab() == "github" and CLAUDE not in window.panes

        window.show_row("PR1", "claude")
        view = window.view()
        assert (window.row, window.tab(), window.current, window.side()) == ("PR1", "claude", CLAUDE, "claude")
        assert isinstance(view.page(), AppPage) and view.page().requestedUrl().toString() == TERMINAL
        # A tab beside GitHub's, which keeps its pane and its strip.
        assert on_show(window) == ALL and window.visible() == ["claude"]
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

        # Behind another tab and in front again: the very same terminal, not a new one.
        window.show_row("PR1", "claude")
        assert window.view() is view
        # Left with its review in front, a pull request comes back with it in front.
        window.show_row("PR2")
        window.show_row("PR1")
        assert window.tab() == "claude" and window.view() is view
    finally:
        window.release()


@needs_qt
def test_a_link_clicked_in_a_terminal_goes_to_the_github_tab_if_it_is_the_pull_requests_and_to_the_browser_if_not(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    opened = []
    monkeypatch.setattr(desktop.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    pull = "https://github.com/openedx/openedx-core/pull/1"
    window = a_window(tmp_path)
    guard = offline(window)
    try:
        window.addresses["PR1"] = pull                   # as the server says it, with where the pull request stands
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        click = asking(window.panes[CLAUDE].page(), qt)

        # A page of the pull request: its GitHub tab comes to the front, at that page.
        assert click("link", id="PR1", url=pull + "/files#diff-0123") is False
        assert (window.row, window.tab()) == ("PR1", "github") and opened == []
        assert window.view().url().toString() == pull + "/files#diff-0123"
        assert CLAUDE in window.panes                    # the terminal is left as it was, behind
        # Anywhere else, GitHub's other pages included: your usual browser, and nothing beside the list moves.
        window.show_row("PR1", "claude")
        for elsewhere in ("https://docs.openedx.org/en/latest/", "https://github.com/openedx/openedx-core/pull/2",
                          "https://github.com/openedx/openedx-core/commit/abc123"):
            click("link", id="PR1", url=elsewhere)
        assert opened == ["https://docs.openedx.org/en/latest/", "https://github.com/openedx/openedx-core/pull/2",
                          "https://github.com/openedx/openedx-core/commit/abc123"]
        assert (window.row, window.tab()) == ("PR1", "claude") and "(other)" not in window.panes
        # Nothing but web addresses is followed, and only a pane's page may ask: the list has its own links.
        for nothing in ("file:///etc/passwd", "javascript:alert(1)", "", "mailto:someone@example.com"):
            click("link", id="PR1", url=nothing)
        asking(window.list.page())("link", id="PR1", url="https://docs.openedx.org/")
        assert len(opened) == 3
    finally:
        window.release()
        del guard


@needs_qt
def test_the_list_of_mentions_has_github_opened_in_your_browser_and_nothing_else(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    opened = []
    monkeypatch.setattr(desktop.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    window = a_window(tmp_path)
    guard = offline(window)
    try:
        ask = asking(window.list.page())
        assert ask("browser", url="https://github.com/openedx/openedx-core/issues/9") is False
        ask("browser", url=f"{BASE}/mentions/PR5/github")         # a masked one, sent on to GitHub by the app
        for nothing in ("https://example.com/", "http://github.com/x", "file:///etc/passwd", "javascript:alert(1)", ""):
            ask("browser", url=nothing)
        assert opened == ["https://github.com/openedx/openedx-core/issues/9", f"{BASE}/mentions/PR5/github"]
        assert window.row is None and "(other)" not in window.panes      # nothing beside the list moves
    finally:
        window.release()
        del guard


@needs_qt
def test_a_link_clicked_before_the_window_knows_where_the_pull_request_is_waits_for_the_server(qt, tmp_path, listening, monkeypatch):
    from review_docket import desktop
    from review_docket.desktop import DocketWindow

    opened = []
    monkeypatch.setattr(desktop.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    pull = "https://github.com/openedx/openedx-core/pull/1"
    port = listening({"tracked": True, "lane": "their_turn", "lane_title": "Their turn", "reason": "Waiting on the author.",
                      "times": "2h", "said": "Waiting on someone else for 2 hours", "review": SESSION, "github": pull})
    window = DocketWindow(f"http://127.0.0.1:{port}", tmp_path)
    guard = offline(window)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        assert wait_for(lambda: window.addresses.get("PR1") == pull)      # the strip's own asking says it too
        window._status_soon.stop()                       # and nothing asks again while the test runs
        window.addresses.clear()                         # as if the strip had not heard back yet
        window.answer(f"{window.base}/shell/link?id=PR1&url={pull}/files", CLAUDE)
        assert window.tab() == "claude"                  # not before the server has said
        assert wait_for(lambda: window.tab() == "github")
        assert window.view().url().toString() == pull + "/files" and window.addresses["PR1"] == pull
        # A server that cannot say: the link is taken for one to somewhere else.
        window.base = "http://127.0.0.1:9"
        other = "https://github.com/openedx/openedx-core/pull/2"
        window.answer(f"{window.base}/shell/link?id=PR2&url={other}", CLAUDE)
        assert wait_for(lambda: opened == [other]) and "PR2" not in window.addresses
    finally:
        window.release()
        del guard


@needs_qt
def test_a_review_whose_terminal_is_open_is_left_where_it_is_whatever_the_row_now_shows(qt, tmp_path):
    window = a_window(tmp_path, keep_open=1)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        mine = window.view()
        # A second review is started and takes the first one's place on the row. While its first pass
        # runs the row has no review to open at all; then it has the newer one.
        window.learn("PR1", "")
        window.learn("PR1", NEWER)
        assert window.review["PR1"] == SESSION and window.view() is mine

        # The details list both. Asked for by name, the newer one is what the Claude panel shows.
        ask = asking(window.list.page())
        ask("row", id="PR1", tab="claude", session=NEWER)
        assert window.review["PR1"] == NEWER and window.current == f"claude:{NEWER}" and window.view() is not mine
        assert CLAUDE in window.panes                 # the older one's terminal is still there to go back to
        ask("row", id="PR1", tab="claude", session=SESSION)
        assert window.view() is mine

        # Once the pull request's panes are closed, to make room for another's, the row's own review is the one to show again.
        window.show_row("PR2")
        assert CLAUDE not in window.panes
        window.learn("PR1", NEWER)
        assert window.review["PR1"] == NEWER
    finally:
        window.release()


@needs_qt
def test_a_session_on_two_pull_requests_has_one_pane_that_goes_with_the_one_on_show(qt, tmp_path):
    window = a_window(tmp_path, keep_open=1)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        mine = window.view()
        assert mine.property("row") == "PR1" and mine.page().requestedUrl().toString() == TERMINAL
        # Its list says it is on PR2 too, and you choose that one: PR2 shows the same pane, as PR2's.
        assert asking(mine.page(), qt)("row", id="PR2", tab="claude", session=SESSION) is False
        assert (window.row, window.tab(), window.view()) == ("PR2", "claude", mine)
        assert mine.property("row") == "PR2" and mine.url().toString() == f"{BASE}/session/{SESSION}/terminal?pr=PR2"
        assert [key for key in window.panes if key.startswith("claude:")] == [CLAUDE]
        # Back to PR1, by its row: the pane comes back to it.
        window.show_row("PR1", "claude")
        assert window.view() is mine and mine.property("row") == "PR1" and mine.url().toString() == TERMINAL
        # PR1's panes closed to make room for another's, the pane goes with them; PR2 makes it again when it is shown.
        window.show_row("PR3")
        assert CLAUDE not in window.panes
        window.show_row("PR2", "claude")
        assert window.view().url().toString() == f"{BASE}/session/{SESSION}/terminal?pr=PR2"
    finally:
        window.release()


@needs_qt
def test_a_claude_panel_in_view_when_its_pull_request_comes_back_shows_the_review_it_has_now(qt, tmp_path):
    import PySide6QtAds as ads

    from review_docket.desktop import START

    first = a_shown_window(qt, tmp_path)
    first.learn("PR1", SESSION)
    first.show_row("PR1", "claude")
    first.dock_manager.addDockWidget(ads.DockWidgetArea.RightDockWidgetArea, first.docks["claude"], first.docks["github"].dockAreaWidget())
    qt.processEvents()
    first.show_row("PR2")
    first._save_state(layout=False)
    first.close()
    first.release()

    again = a_shown_window(qt, tmp_path)
    try:
        # The list says which review the row has as it asks for the row. This time, none: the panel, in view
        # beside GitHub, offers to start one.
        ask = asking(again.list.page())
        ask("row", id="PR1", tab="", session="")
        qt.processEvents()
        assert beside(again, "github", "claude") and again.visible() == ["github", "claude"]
        assert f"{START}PR1" in again.panes and CLAUDE not in again.panes
        again.put_panels_away()
        # And had the review still been there, the panel would have come back with its terminal.
        ask("row", id="PR1", tab="", session=SESSION)
        qt.processEvents()
        assert CLAUDE in again.panes and f"{START}PR1" not in again.panes
    finally:
        again.close()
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
        # Squeezed further, the times are cut short too, rather than running off the end of the strip.
        window.splitter.setSizes([1600 - 300, 300])
        qt.processEvents()
        assert on_screen(window.times).endswith("…") and window.times.toolTip() == standing["said"]
        assert window.times.geometry().right() <= strip.width()

        # Binoculars only for a pull request you only watch, saying why when the pointer rests on them.
        assert window.watching.isHidden()
        window._show_status({**standing, "watching": "You watch its repository."})
        assert not window.watching.isHidden() and window.watching.toolTip() == "Watching. You watch its repository."
        assert window.watching.pixmap().deviceIndependentSize().width() >= 16
        window._show_status(standing)
        assert window.watching.isHidden()

        # Going to another pull request clears the strip until the server answers for it, and nothing at all
        # with nothing on show. Damaged or missing words say nothing rather than something wrong.
        window.put_panels_away()
        assert window.reason.text() == window.times.text() == "" and window.status is None
        window._show_status({"reason": ["x"], "said": 7})
        assert window.reason.text() == window.times.text() == ""
    finally:
        window.close()
        window.release()


def mark_at(window):
    """The middle of the Claude tab's mark, as its icon draws it: on a square 64 across, at the right."""
    return window.docks["claude"].icon().pixmap(64, 64).toImage().pixelColor(50, 32)


def name_starts(window, panel):
    """How far into its tab a panel's name starts."""
    tab = window.docks[panel].tabWidget()
    return next(child for child in tab.children() if type(child).__name__ == "CElidingLabel").x()


def room_after_name(window, panel):
    """How much room a panel's tab leaves after its name, up to the line at the tab's end."""
    tab = window.docks[panel].tabWidget()
    name = next(child for child in tab.children() if type(child).__name__ == "CElidingLabel")
    return tab.width() - 1 - (name.x() + name.width())


@needs_qt
def test_each_tab_has_as_much_room_after_its_name_as_before_it_marked_or_not(qt, tmp_path):
    from review_docket.desktop import MARK_SHARE, PANELS

    window = a_shown_window(qt, tmp_path)
    claude = window.docks["claude"].tabWidget()
    try:
        window._status_soon.stop()
        window.show_row("PR1")
        qt.processEvents()
        before = name_starts(window, "github")
        assert before > 0
        for panel in PANELS:
            assert (name_starts(window, panel), room_after_name(window, panel)) == (before, before), panel
        # With its mark, the Claude tab is wider, its mark where the other names start and its own as far from its end.
        unmarked = claude.width()
        window._show_status({"reason": "r", "said": "s", "claude": {"kind": "asking", "label": "Input needed", "sentence": ""}})
        assert wait_for(lambda: claude.width() > unmarked and claude.width() == claude.sizeHint().width(), 1000)
        icon = next(child for child in claude.children() if type(child).__name__ == "QLabel")
        assert icon.x() + round(icon.width() * (1 - MARK_SHARE)) == before and room_after_name(window, "claude") == before
    finally:
        window.close()
        window.release()


@needs_qt
def test_the_claude_tab_is_marked_with_what_the_rows_session_is_doing(qt, tmp_path):
    from PySide6.QtGui import QColor

    from review_docket.desktop import MARK_COLORS, MARK_SHARE, PULSE_STEPS, _is_dark

    window = a_shown_window(qt, tmp_path)
    tab = window.docks["claude"].tabWidget()

    def marked(kind, label="", sentence=""):
        window._show_status({"reason": "r", "said": "s", "claude": {"kind": kind, "label": label, "sentence": sentence}})
        qt.processEvents()
        return window._marked

    try:
        window._status_soon.stop()
        window.show_row("PR1")
        qt.processEvents()
        # No session: no mark, and no room kept for one. The name starts where the other tabs' names do, and
        # there is nothing to say.
        assert window._marked is None and window.docks["claude"].icon().isNull() and tab.toolTip() == ""
        assert name_starts(window, "claude") == name_starts(window, "github")
        plain = tab.width(), window.docks["details"].tabWidget().x()
        # Waiting on you: the list's iris, and the row's words when the pointer rests on the tab.
        assert marked("asking", "Input needed", "Claude asked you something 4m ago, and is waiting for your answer.") == "for_you"
        assert mark_at(window) == QColor(MARK_COLORS["for_you"]["dark" if _is_dark() else "light"])
        assert tab.toolTip() == "Input needed. Claude asked you something 4m ago, and is waiting for your answer."
        # The tab makes room for its mark, and the one after it moves over as far. The mark is drawn at the right
        # of its icon, and starts where the other tabs' names do.
        assert wait_for(lambda: window.docks["details"].tabWidget().x() - plain[1] == tab.width() - plain[0] > 0, 1000)
        assert tab.width() == tab.sizeHint().width()
        icon = next(child for child in tab.children() if type(child).__name__ == "QLabel")
        assert icon.x() + round(icon.width() * (1 - MARK_SHARE)) == name_starts(window, "github")
        for kind, mark in (("ready", "for_you"), ("done", "for_you"), ("failed", "failed"), ("open", None), ("stopped", None), ("what", None)):
            assert marked(kind, "Words") == mark, kind
        # A label that ends in its own question mark needs no full stop after it.
        assert marked("quiet", "Stuck?", "Claude was mid-task.") == "stuck" and tab.toolTip() == "Stuck? Claude was mid-task."

        # At work, it pulses: strong, fading to a quarter, and back. Not while you can see the Claude panel, whose
        # terminal shows as much; its words are still there for the pointer.
        assert marked("working", "Working", "Claude is working in this session.") == "busy" and window._pulse.isActive()
        strong = mark_at(window).alpha()
        for _ in range(PULSE_STEPS // 2):
            window._step_pulse()
        assert 0 < mark_at(window).alpha() < strong * 0.3
        window.show_row("PR1", "claude")
        qt.processEvents()
        assert window._marked is None and not window._pulse.isActive() and window.docks["claude"].icon().isNull()
        assert tab.toolTip() == "Working. Claude is working in this session."
        window.show_row("PR1", "github")
        qt.processEvents()
        assert window._marked == "busy" and window._pulse.isActive() and mark_at(window).alpha() == strong

        # No session, or words that make no sense: no mark. Nor once the pull request is put away.
        window._show_status({"reason": "r", "said": "s", "claude": None})
        assert window._marked is None and not window._pulse.isActive() and tab.toolTip() == ""
        # Without its mark, the tab is as it was before it had one.
        assert wait_for(lambda: (tab.width(), window.docks["details"].tabWidget().x()) == plain, 1000)
        assert name_starts(window, "claude") == name_starts(window, "github")
        window._show_status({"claude": {"kind": 7, "label": ["x"], "sentence": None}})
        assert window._marked is None and tab.toolTip() == ""
        marked("asking", "Input needed", "Claude asked you something.")
        window.put_panels_away()
        assert window.claude is None and window._marked is None and tab.toolTip() == ""
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_change_to_a_claude_session_has_the_strip_ask_again_and_sooner_while_one_is_at_work(qt, tmp_path, monkeypatch):
    from review_docket import desktop
    from review_docket.desktop import DocketWindow

    monkeypatch.setattr(desktop, "SESSIONS_EVERY", {True: 40, False: 60_000})
    standing = {"tracked": True, "lane": "your_turn", "lane_title": "Your turn", "reason": "r", "times": "", "said": "", "review": ""}
    answers = {
        "/sessions/status": {"version": "1.4", "moving": True},
        "/pr/PR1/status": {**standing, "claude": {"kind": "running", "label": "Reviewing", "sentence": "Claude started."}},
    }
    asked = []

    class Handler(Answer):
        def do_GET(self):  # noqa: N802 (http.server's naming)
            asked.append(self.path)
            self.body = json.dumps(answers.get(self.path, {})).encode()
            super().do_GET()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    window = DocketWindow(f"http://127.0.0.1:{server.server_address[1]}", tmp_path)
    try:
        window._status_soon.stop()                       # only a change to a session asks again here
        window.show_row("PR1")
        assert wait_for(lambda: window._marked == "busy")
        # Asked again and again while a session is at work, the server says nothing has changed: nor does the strip ask.
        answers["/pr/PR1/status"] = {**standing, "claude": {"kind": "ready", "label": "Review ready", "sentence": "Done."}}
        before = asked.count("/sessions/status")
        assert wait_for(lambda: asked.count("/sessions/status") >= before + 3)
        assert asked.count("/pr/PR1/status") == 1 and window._marked == "busy"
        # Something changed: the strip asks, and the tab is marked anew. With nothing at work, it waits longer to ask again.
        answers["/sessions/status"] = {"version": "1.5", "moving": False}
        assert wait_for(lambda: window._marked == "for_you") and window.docks["claude"].tabWidget().toolTip() == "Review ready. Done."
        assert wait_for(lambda: window._sessions_soon.interval() == 60_000)
    finally:
        window.release()
        server.shutdown()
        server.server_close()
    assert not window._sessions_soon.isActive() and not window._pulse.isActive()


@needs_qt
def test_the_server_saying_a_pull_request_has_a_review_brings_its_terminal_even_with_the_list_put_away(qt, tmp_path, listening):
    from review_docket.desktop import DocketWindow

    port = listening({"tracked": True, "lane": "their_turn", "lane_title": "Their turn", "reason": "Waiting on the author.",
                      "times": "2h", "said": "Waiting on someone else for 2 hours", "review": SESSION})
    window = DocketWindow(f"http://127.0.0.1:{port}", tmp_path)
    try:
        window.show_row("PR1", "claude")
        window.toggle_list(False)
        assert window.list.isHidden()
        assert wait_for(lambda: window.current == CLAUDE)
        assert window.reason.text() == "Waiting on the author." and window.review["PR1"] == SESSION
    finally:
        window.release()


@needs_qt
def test_the_strip_has_the_lists_button_then_the_words_then_the_reset_and_close_and_no_way_to_turn_panels_off(qt, tmp_path):
    from PySide6.QtWidgets import QFrame, QToolButton

    window = a_window(tmp_path)
    try:
        strip = window.list_toggle.parentWidget().layout()
        order = [strip.itemAt(index).widget() for index in range(strip.count()) if strip.itemAt(index).widget()]
        at = order.index
        assert at(window.list_toggle) < at(window.reason) < at(window.times) < at(window.reset_tabs) < at(window.close_panels)
        # Those three are the strip's only buttons: there is no menu of panels to turn on and off one by one. The close
        # button puts them all away together.
        assert window.strip.findChildren(QToolButton) == [window.list_toggle, window.reset_tabs, window.close_panels]
        assert not hasattr(window, "toggle") and not hasattr(window, "panels_button")
        # Nor any line between the list's button and the words.
        assert not [frame for frame in window.strip.findChildren(QFrame) if frame.frameShape() == QFrame.Shape.VLine]
    finally:
        window.release()


@needs_qt
def test_the_lists_button_is_drawn_as_the_reset_is_with_nothing_behind_it_for_being_on(qt, tmp_path):
    window = a_shown_window(qt, tmp_path)
    try:
        window.show_row("PR1")
        qt.processEvents()
        button = window.list_toggle
        # A square behind it only under the pointer, or pressed, as behind the reset.
        assert button.styleSheet() == window.reset_tabs.styleSheet() == window.close_panels.styleSheet() and ":checked" not in button.styleSheet()
        on = button.grab().toImage()
        window.list_key.trigger()
        qt.processEvents()
        assert not button.isChecked() and button.grab().toImage() == on
    finally:
        window.close()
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
        assert page.acceptNavigationRequest(QUrl(f"{BASE}/session/{SESSION}/terminal/socket"), clicked, True) is False
        # The same page for another pull request that has the session: a session on two moves between them.
        assert page.acceptNavigationRequest(QUrl(f"{BASE}/session/{SESSION}/terminal?pr=PR2"), clicked, True) is True
        # A link Claude printed goes to the pane for odds and ends, and the terminal is left as it was.
        assert page.acceptNavigationRequest(QUrl("https://example.invalid/docs"), clicked, True) is False
        assert window.current == "(other)" and CLAUDE in window.panes

        # The page's own link to the pull request: its GitHub panel is brought forward, as the list would.
        assert ask("row", id="PR1", tab="github") is False
        assert (window.row, window.tab()) == ("PR1", "github") and on_show(window) == ALL

        # A session ended in its terminal leaves the tab where it is: the page itself says it has ended, and
        # offers to resume it. Nothing a page can ask for closes a tab, or a pane.
        assert ask("close") is False
        assert CLAUDE in window.panes and window.row == "PR1" and on_show(window) == ALL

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
        assert (window.row, window.tab()) == ("PR1", "claude") and window.view() is window.panes[CLAUDE]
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
def test_an_empty_terminal_that_follows_the_desktop_is_dark_or_light_as_the_desktop_is(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    dark = [True]
    monkeypatch.setattr(desktop, "_is_dark", lambda: dark[0])
    window = a_window(tmp_path)                                  # following the desktop, unless told otherwise
    try:
        assert window.terminal_theme == "auto"
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        assert window.view().page().backgroundColor().name() == "#12161c"
        dark[0] = False                                          # the desktop goes light while the window is open
        window._tint_all()
        assert window.view().page().backgroundColor().name() == "#fbfcfd"
    finally:
        window.release()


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


# A list page with nothing but a top bar: 50 of its pixels tall, the page's colours, the words of the group at its
# right 15 of its pixels tall, though the list's age among them is smaller, and two halves that sit side by side in a list 800 wide or more and wrap onto a second
# line in a narrower one.
BAR_PAGE = b"""<!doctype html><html><body style="margin:0; background:#1a1f26; color:#e7ecf2">
<header class="bar" style="display:flex; flex-wrap:wrap; border-bottom:1px solid #353f4c; box-sizing:border-box">
<span style="display:inline-block; width:400px; height:49px"></span><span style="display:inline-block; width:400px; height:49px; overflow:hidden">
<span id="sync" style="font-size:15px"><span id="sync-text" style="font-size:12px">3m</span></span></span>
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
        window._sizes = [900, 700]
        window.show()
        window.show_row("PR1")
        loads = []
        window.list.loadFinished.connect(loads.append)
        assert wait_for(lambda: window.strip.height() == 50), (window.strip.height(), window._list_bar, window.list.url().toString())
        assert True in loads                          # the page loaded in full before it said anything of its bar
        assert window.strip.minimumHeight() == window.strip.maximumHeight() == 50          # held there
        sheet = window.strip.styleSheet()
        assert "background: #1a1f26" in sheet and "border-bottom: 1px solid #353f4c" in sheet
        assert window.reason.styleSheet() == "color: #e7ecf2;" and "rgba(231, 236, 242, 0.7)" in window.times.styleSheet()
        # Its words are as big as the bar's, not as the list's age among them, the reason still in bold.
        assert window.reason.font().pixelSize() == window.times.font().pixelSize() == 15
        assert window.reason.font().bold() and not window.times.font().bold()
        assert window.list_toggle.iconSize().height() < 50 and window.reset_tabs.iconSize() == window.close_panels.iconSize() == window.list_toggle.iconSize()

        # The list's words made bigger or smaller: its bar is too, and the strip follows.
        window._set_zoom("list", 1.5)
        assert wait_for(lambda: window.strip.height() == 75)
        assert window.reason.font().pixelSize() == window.times.font().pixelSize() == round(15 * 1.5)
        window._set_zoom("list", 0.25)
        assert wait_for(lambda: window.strip.height() == STRIP_LEAST)              # but never too short for its button
        assert window.list_toggle.iconSize().height() <= STRIP_LEAST and window.reset_tabs.iconSize() == window.close_panels.iconSize() == window.list_toggle.iconSize()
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
        # A size for its words that makes no sense leaves the strip's words at the desktop's own size.
        own = window.reason.font().pixelSize(), window.reason.font().pointSizeF()
        for font in ('"15"', "true", "0", "-3", "900", "null"):
            window._list_bar_said(f'{{"height": 40, "background": "rgb(1, 2, 3)", "font": {font}}}')
            assert window._list_bar["font"] is None and (window.reason.font().pixelSize(), window.reason.font().pointSizeF()) == own
        window._list_bar_said('{"height": 40, "background": "rgb(1, 2, 3)", "font": 13.5}')
        assert window.reason.font().pixelSize() == 14 and window.times.font().pixelSize() == 14
    finally:
        window.release()


# --------------------------------------------- what a GitHub panel changes


class Recorder(http.server.BaseHTTPRequestHandler):
    """Notes each form posted to it, and answers it as `answer` says. Anything asked for otherwise is not found."""

    def do_POST(self):  # noqa: N802 (http.server's naming)
        from urllib.parse import parse_qs

        length = int(self.headers.get("Content-Length") or 0)
        form = {name: values[-1] for name, values in parse_qs(self.rfile.read(length).decode()).items()}
        self.posted.append((self.path, form, self.headers.get("Content-Type")))
        body = json.dumps(self.answer(form)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def recording():
    """Start a local server that notes each form posted to it, answering as the function given says, and return its
    port and the list it notes them in."""
    servers = []

    def start(answer) -> tuple[int, list]:
        posted = []
        handler = type("Handler", (Recorder,), {"answer": staticmethod(answer), "posted": posted})
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_address[1], posted

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


class Sent:
    """A request as Qt shows it to an interceptor: what it asks, where it goes, and the address of the page sending it."""

    def __init__(self, method: bytes, to: str, page: str) -> None:
        self.method, self.to, self.page = method, to, page

    def requestMethod(self):  # noqa: N802 (Qt's naming)
        from PySide6.QtCore import QByteArray

        return QByteArray(self.method)

    def requestUrl(self):  # noqa: N802
        from PySide6.QtCore import QUrl

        return QUrl(self.to)

    def firstPartyUrl(self):  # noqa: N802
        from PySide6.QtCore import QUrl

        return QUrl(self.page)


PULL = "https://github.com/openedx/openedx-core/pull/7"


@needs_qt
def test_a_github_page_is_heard_sending_github_a_change_but_not_reading_it(qt):
    from review_docket.desktop import ChangeHeard

    heard = []
    changes = ChangeHeard(heard.append)
    for method in (b"POST", b"PUT", b"PATCH", b"DELETE", b"post"):
        changes.interceptRequest(Sent(method, f"{PULL}/merge", f"{PULL}/files"))
    assert heard == [f"{PULL}/files"] * 5          # the page that sent it, which says the pull request
    for method, to in (
        (b"GET", f"{PULL}/files"), (b"HEAD", PULL), (b"OPTIONS", "https://github.com/_graphql"),
        (b"POST", "https://collector.github.com/github/collect"), (b"POST", "https://api.github.com/_private/browser/stats"),
        (b"POST", "http://github.com/openedx/openedx-core/pull/7/merge"), (b"POST", "http://127.0.0.1:8642/sync"),
    ):
        changes.interceptRequest(Sent(method, to, PULL))
    assert len(heard) == 5


@needs_qt
def test_each_github_pane_and_no_other_passes_on_what_its_page_sends_github(qt, tmp_path):
    from review_docket.desktop import OTHER

    window = a_window(tmp_path)
    heard = []
    window.heard_change = heard.append        # what each GitHub pane is made to tell
    guard = offline(window)
    try:
        window.show_row("PR1", "github")
        window.show_row("PR1", "details")
        window.open_other()                   # the pane for odds and ends: GitHub too
        for key in ("github:PR1", OTHER):
            window.panes[key].page()._changes.interceptRequest(Sent(b"POST", f"{PULL}/reviews", f"{PULL}/files"))
        assert heard == [f"{PULL}/files"] * 2
        assert not hasattr(window.panes["details:PR1"].page(), "_changes")
    finally:
        window.release()
        del guard


@needs_qt
def test_a_pull_request_changed_in_a_github_panel_is_fetched_again_once_the_panels_are_quiet(qt, tmp_path, recording, monkeypatch):
    from review_docket import desktop

    monkeypatch.setattr(desktop, "CHANGES_SETTLE", 300)
    port, posted = recording(lambda form: {"tracked": True, "changed": form["number"] == "7"})
    window = desktop.DocketWindow(f"http://127.0.0.1:{port}", tmp_path)
    ended = []
    window._job_ended = lambda: ended.append(True)
    try:
        window.heard_change(f"{PULL}/files")
        window.heard_change(PULL + "#pullrequestreview-1")                 # a review and its comments: one fetch
        window.heard_change("https://github.com/openedx/openedx-platform/pull/8/files")
        for elsewhere in (
            "https://github.com/openedx/openedx-core", "https://github.com/openedx/openedx-core/issues/7",
            f"http://127.0.0.1:{port}/pr/PR7", "https://github.com.evil.example/openedx/openedx-core/pull/7",
        ):
            window.heard_change(elsewhere)
        qt.processEvents()
        assert posted == []                    # not at once: GitHub may not be done with it
        assert wait_for(lambda: len(posted) == 2)
        assert sorted((path, form["repo"], form["number"], kind) for path, form, kind in posted) == [
            ("/refresh", "openedx/openedx-core", "7", "application/x-www-form-urlencoded"),
            ("/refresh", "openedx/openedx-platform", "8", "application/x-www-form-urlencoded"),
        ]
        # Only the one whose fetch changed something has the pages look again.
        assert wait_for(lambda: len(ended) == 1)
        assert not wait_for(lambda: len(ended) > 1 or len(posted) > 2, 600)
    finally:
        window.release()


@needs_qt
def test_a_github_panel_that_keeps_sending_changes_still_has_its_pull_request_fetched_again(qt, tmp_path, recording, monkeypatch):
    from PySide6.QtTest import QTest

    from review_docket import desktop

    monkeypatch.setattr(desktop, "CHANGES_SETTLE", 150)
    monkeypatch.setattr(desktop, "CHANGES_WAIT_AT_MOST", 400)
    port, posted = recording(lambda form: {"tracked": True, "changed": False})
    window = desktop.DocketWindow(f"http://127.0.0.1:{port}", tmp_path)
    try:
        for _ in range(40):                    # a change every 30 milliseconds, never quiet for long enough
            window.heard_change(PULL)
            QTest.qWait(30)
        assert posted, "it was never fetched"
    finally:
        window.release()


# ------------------------------------------------------ a pull request's notes


def notes(pr: str) -> str:
    return f"{BASE}/pr/{pr}/notes"


@needs_qt
def test_a_pull_requests_notes_are_a_panel_of_their_own_with_the_keys_of_the_details(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.show_row("PR1", "notes")
        qt.processEvents()
        assert (window.row, window.tab(), window.side(), window.current) == ("PR1", "notes", "notes", "notes:PR1")
        assert window.view().page().requestedUrl().toString() == notes("PR1")
        assert together(window, "github", "notes") and tab_order(window) == ALL       # the last tab, to begin with
        window.view().setFocus()
        qt.processEvents()
        keys = (window.back, window.forward, window.reload, window.home, window.close_action)
        # What you type is yours: F5 and the Alt arrows too. Ctrl+W still puts the panels away.
        assert [[key.toString() for key in action.shortcuts()] for action in keys] == [[], [], [], [], ["Ctrl+W"]]
        assert window.zoom_side() == "notes"
        window.step_zoom(1)
        assert window.zoom["notes"] == 1.1 and window.zoom["details"] == 1.0      # a zoom of their own
    finally:
        window.close()
        window.release()


@needs_qt
def test_an_arrangement_from_before_the_notes_puts_them_beside_githubs_tab_not_out_of_the_window(qt, tmp_path):
    import base64
    import re

    import PySide6QtAds as ads
    from PySide6.QtCore import QByteArray, qUncompress

    window = a_shown_window(qt, tmp_path)
    try:
        window.show_row("PR1", "details")
        window.dock_manager.addDockWidget(ads.DockWidgetArea.BottomDockWidgetArea, window.docks["details"], window.docks["github"].dockAreaWidget())
        qt.processEvents()
        window.show_row("PR2")
        # As a window with only three panels wrote it down. ADS reads its record unpacked as well as packed.
        record = bytes(qUncompress(QByteArray.fromBase64(window.arrangement_of("PR1").encode()))).decode()
        record = re.sub(r'<Widget Name="panel-notes"[^>]*/>', "", record).replace('Tabs="3"', 'Tabs="2"')
        assert "panel-notes" not in record and "panel-details" in record
        window.arrangements["PR1"] = base64.b64encode(record.encode()).decode()

        window.show_row("PR1")
        qt.processEvents()
        assert under(window, "github", "details")                         # the rest as it was
        assert on_show(window) == ALL and together(window, "github", "notes") and tab_order(window)[-1] == "notes"
        assert not window.dock_manager.floatingWidgets() and window.tab() == "details"     # the one you were last in
        window.show_row("PR1", "notes")
        assert window.view().page().requestedUrl().toString() == notes("PR1")
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_notes_pane_saves_what_it_has_not_yet_saved_before_it_goes(qt, tmp_path):
    from review_docket.desktop import FLUSH

    window = a_shown_window(qt, tmp_path, keep_open=1)
    try:
        window.show_row("PR1", "notes")
        view = window.view()
        asked = []
        view.page().runJavaScript = lambda script, answer: asked.append((script, answer))
        window.show_row("PR2")                                # PR1's panes closed to make room for PR2's
        assert window.row == "PR2" and "notes:PR1" not in window.panes
        assert [script for script, _ in asked] == [FLUSH]
        assert id(view) in window._going                        # still there, saving
        asked[0][1](True)                                       # saved
        assert id(view) not in window._going
    finally:
        window.close()
        window.release()


@needs_qt
def test_closing_the_window_waits_for_every_notes_page_to_save(qt, tmp_path):
    from PySide6.QtCore import QTimer

    from review_docket.desktop import FLUSH

    window = a_shown_window(qt, tmp_path)
    try:
        asked = []
        for pr in ("PR1", "PR2"):
            window.show_row(pr, "notes")
            page = window.view().page()

            def later(script, answer, pr=pr):
                asked.append((pr, script))
                QTimer.singleShot(100, lambda: (asked.append((pr, "saved")), answer(True)))

            page.runJavaScript = later
        window.close()
        assert sorted(asked) == sorted([("PR1", FLUSH), ("PR1", "saved"), ("PR2", FLUSH), ("PR2", "saved")])
    finally:
        window.release()


def pointer_into(view) -> None:
    """The pointer comes into a page, as Qt tells it."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QEnterEvent
    from PySide6.QtWidgets import QApplication

    middle = QPointF(view.rect().center())
    QApplication.sendEvent(view, QEnterEvent(middle, middle, QPointF(view.mapToGlobal(view.rect().center()))))


@needs_qt
def test_with_focus_follows_mouse_the_page_the_pointer_comes_into_takes_the_keyboard(qt, tmp_path):
    window = a_shown_window(qt, tmp_path, focus_follows_mouse=True)
    try:
        window.activateWindow()
        window.show_row("PR1", "details")
        window.show_row("PR1", "github")
        github_pane = window.panes["github:PR1"]
        window.list.setFocus()
        qt.processEvents()

        pointer_into(github_pane)
        assert has_keyboard(window, github_pane)
        pointer_into(window.list)
        assert has_keyboard(window, window.list)

        # A box you are typing in keeps the keyboard: the pointer crossing a page on its way is not a click.
        window.edit_address()
        qt.processEvents()
        assert window.address.hasFocus()
        pointer_into(window.list)
        assert window.address.hasFocus()
    finally:
        window.close()


@needs_qt
def test_without_focus_follows_mouse_the_keyboard_stays_where_it_was(qt, tmp_path):
    window = a_shown_window(qt, tmp_path)
    try:
        window.activateWindow()
        window.show_row("PR1", "github")
        window.list.setFocus()
        qt.processEvents()
        pointer_into(window.panes["github:PR1"])
        assert has_keyboard(window, window.list) and window.pointer_focus is None
    finally:
        window.close()
