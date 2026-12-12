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
    module.run = lambda base, data_dir, keep_open=12, terminal_theme="dark", check=None: (
        opened.append((base, data_dir, keep_open, check)) or 0
    )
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


# -------------------------------------------------------------------- zoom


@needs_qt
def test_each_side_is_zoomed_on_its_own_and_in_the_steps_a_browser_uses(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        assert window.zoom == {"list": 1.0, "github": 1.0, "claude": 1.0}
        window.step_zoom(1, "list")
        window.step_zoom(1, "list")
        assert window.zoom == {"list": 1.25, "github": 1.0, "claude": 1.0}                # two sizes up, as from 100% to 125%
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
        window.show_pane("PR1", to("PR1"))
        first = window.view()
        window.step_zoom(1, "github")
        window.step_zoom(1, "github")
        assert first.zoomFactor() == pytest.approx(1.25)
        assert window.welcome.zoomFactor() == pytest.approx(1.25)
        assert window.list.zoomFactor() == pytest.approx(1.0)

        window.show_pane("PR2", to("PR2"))                                  # a pane that did not exist when you zoomed
        assert window.view().zoomFactor() == pytest.approx(1.25)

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
    first.close()                                   # the layout is written down as the window closes
    first.release()
    layout = json.loads((tmp_path / "desktop" / "window.json").read_text())
    assert layout["zoom"] == {"list": 1.0, "github": 1.0, "claude": 1.0}

    second = a_window(tmp_path)
    second.step_zoom(1, "list")
    second.step_zoom(1, "list")
    second.step_zoom(1, "github")
    # Written down at once, not at closing time, and without disturbing the layout saved before.
    kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
    assert kept["zoom"] == {"list": 1.25, "github": 1.1, "claude": 1.0}
    assert (kept["geometry"], kept["splitter"]) == (layout["geometry"], layout["splitter"])
    second.release()                                # as if it had been killed: no closing, no farewell

    third = a_window(tmp_path)
    try:
        assert third.zoom == {"list": 1.25, "github": 1.1, "claude": 1.0}
        assert third.list.zoomFactor() == pytest.approx(1.25)
        third.show_pane("PR1", to("PR1"))
        assert third.view().zoomFactor() == pytest.approx(1.1)
    finally:
        third.release()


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
        assert window.zoom == {"list": 1.0, "github": 1.0, "claude": 1.0}
    finally:
        window.release()


@needs_qt
def test_a_self_check_leaves_no_zoom_or_layout_behind(qt, tmp_path):
    window = a_window(tmp_path)
    window.remember = False
    window.step_zoom(1, "list")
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
        assert window.zoom == {"list": 1.0, "github": 1.1, "claude": 1.0}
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
        window.show_pane("PR1", to("PR1"))
        assert window.view().page().backgroundColor().name() == "#0d1117"      # GitHub's dark background
        assert window.welcome.page().backgroundColor().name() == "#0d1117"
        assert window.list.page().backgroundColor().name() == "#1a1f26"        # this app's own dark background

        # The desktop goes light while the window is open: every view follows, old and new.
        monkeypatch.setattr(desktop, "_is_dark", lambda: False)
        window._tint_all()
        assert window.view().page().backgroundColor().name() == "#ffffff"
        assert window.list.page().backgroundColor().name() == "#eef1f5"
        window.show_pane("PR2", to("PR2"))
        assert window.view().page().backgroundColor().name() == "#ffffff"
    finally:
        window.release()


@needs_qt
def test_the_loading_line_follows_the_pane_on_show(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        assert window.progress.value() == 0 and not window.progress.isTextVisible()
        window.show_pane("PR1", to("PR1"))
        first = window.view()
        window._loading(first, 40)
        assert window.progress.value() == 40

        window.show_pane("PR2", to("PR2"))
        second = window.view()
        window._loading(second, 100)                # this one has finished
        assert window.progress.value() == 0         # a full line is no line: it rests empty
        window._loading(first, 75)                  # the hidden one loads on, unseen
        assert window.progress.value() == 0

        window.show_pane("PR1", to("PR1"))          # back to it: the line shows where it has got to
        assert window.progress.value() == 75
        window.close_pane()
        window.close_pane()
        assert window.current is None and window.progress.value() == 0
    finally:
        window.release()


@needs_qt
def test_the_window_icon_is_a_real_picture(qt):
    from PySide6.QtGui import QIcon

    from review_docket.desktop import ICON

    assert ICON.is_file()
    assert not QIcon(str(ICON)).pixmap(64, 64).isNull()


# ------------------------------------------------- a Claude session's terminal

SESSION = "0a1b2c3d-1111-2222-3333-444455556666"
TERMINAL = f"{BASE}/session/{SESSION}/terminal"
CLAUDE = f"claude:{SESSION}"


@needs_qt
def test_a_terminal_is_told_from_every_other_address():
    from review_docket.desktop import is_terminal

    assert is_terminal(TERMINAL, BASE)
    assert not is_terminal(TERMINAL + "/socket", BASE)
    assert not is_terminal(f"{BASE}/session/{SESSION}/open", BASE)
    assert not is_terminal(f"{BASE}/session/../terminal", BASE)
    assert not is_terminal(f"http://127.0.0.1:10/session/{SESSION}/terminal", BASE)       # some other server's page
    assert not is_terminal(f"https://github.com/session/{SESSION}/terminal", BASE)


@needs_qt
def test_a_session_gets_a_terminal_pane_with_no_browser_strip(qt, tmp_path):
    from review_docket.desktop import GitHubPage, TerminalPage

    window = a_window(tmp_path)
    try:
        window.show_pane("PR1", to("PR1"))
        assert window.side() == "github" and not window.bar.isHidden() and window.close_action.isEnabled()

        window.show_pane(CLAUDE, TERMINAL)
        view = window.view()
        assert window.current == CLAUDE and window.side() == "claude"
        assert isinstance(view.page(), TerminalPage)
        assert view.page().requestedUrl().toString() == TERMINAL
        # The terminal's page has its own bar. The strip is put away, and its keys with it, so that
        # Ctrl+W, F5 and the Alt arrows are typed into Claude Code and do nothing to the pane.
        assert window.bar.isHidden()
        for action in (window.back, window.forward, window.reload, window.close_action, window.outside):
            assert not action.isEnabled()
        # The page is told it is in this window, and may copy and paste.
        assert [script.name() for script in view.page().scripts().toList()] == ["review-docket-desktop"]
        settings = view.page().settings()
        assert settings.testAttribute(settings.WebAttribute.JavascriptCanAccessClipboard)
        assert settings.testAttribute(settings.WebAttribute.JavascriptCanPaste)

        # Back to GitHub: the strip returns. And back again: the very same terminal, not a new one.
        window.show_pane("PR1", to("PR1"))
        assert isinstance(window.view().page(), GitHubPage)
        assert not window.bar.isHidden() and window.close_action.isEnabled()
        window.show_pane(CLAUDE, TERMINAL)
        assert window.view() is view and list(window.panes) == ["PR1", CLAUDE]
    finally:
        window.release()


@needs_qt
def test_a_terminal_page_stays_put_and_asks_the_window_to_close_it(qt, tmp_path):
    from urllib.parse import urlencode

    from PySide6.QtCore import QUrl
    from PySide6.QtWebEngineCore import QWebEnginePage

    window = a_window(tmp_path)
    try:
        window.show_pane("PR1", to("PR1"))
        window.show_pane(CLAUDE, TERMINAL)
        page = window.view().page()
        clicked = QWebEnginePage.NavigationType.NavigationTypeLinkClicked

        assert page.acceptNavigationRequest(QUrl(TERMINAL), clicked, True) is True                 # a reload
        assert page.acceptNavigationRequest(QUrl(BASE + "/"), clicked, True) is False              # it is not a browser
        # A link Claude printed goes to the pane for odds and ends, and the terminal is left as it was.
        assert page.acceptNavigationRequest(QUrl("https://example.invalid/docs"), clicked, True) is False
        assert window.current == "(other)" and CLAUDE in window.panes

        # The page's own link to the pull request: its GitHub pane is shown, as the list would show it.
        ask = urlencode({"to": to("PR1"), "id": "PR1"})
        assert page.acceptNavigationRequest(QUrl(f"{BASE}/shell/show?{ask}"), clicked, True) is False
        qt.processEvents()
        assert window.current == "PR1"

        # Its session has been ended: the pane goes, once the page's request has been answered.
        window.show_pane(CLAUDE, TERMINAL)
        assert page.acceptNavigationRequest(QUrl(BASE + "/shell/close"), clicked, True) is False
        assert CLAUDE in window.panes
        qt.processEvents()
        assert CLAUDE not in window.panes and window.current == "PR1" and not window.bar.isHidden()
    finally:
        window.release()


@needs_qt
def test_terminals_have_a_zoom_of_their_own(qt, tmp_path):
    window = a_window(tmp_path)
    window.show_pane("PR1", to("PR1"))
    window.show_pane(CLAUDE, TERMINAL)
    terminal = window.view()
    assert window.zoom_side() == "claude"           # the zoom keys act on what is beside the list
    window.step_zoom(1)
    window.step_zoom(1)
    assert window.zoom == {"list": 1.0, "github": 1.0, "claude": 1.25}
    assert terminal.zoomFactor() == pytest.approx(1.25)
    assert window.panes["PR1"].zoomFactor() == pytest.approx(1.0)
    window.release()

    again = a_window(tmp_path)                      # remembered, like the other two
    try:
        assert again.zoom["claude"] == 1.25
        again.show_pane(CLAUDE, TERMINAL)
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
                window.show_pane(CLAUDE, TERMINAL)
                assert window.view().page().backgroundColor().name() == colour
                window._tint_all()
                assert window.view().page().backgroundColor().name() == colour
            finally:
                window.release()
