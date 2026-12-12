"""Review Docket as a desktop window: the list on the left, GitHub or Claude on the right.

GitHub does not allow its pages inside another page, so a browser tab cannot show
the list and a pull request side by side. A window of our own can. It holds
browser views side by side; GitHub is the whole page of the one on the right, not
a frame inside the list, so GitHub's rule does not come into it.

Every pull request you open gets a GitHub pane of its own, and only one is shown
at a time. Going back to a pull request shows its pane exactly as you left it:
the tab you were on, how far you had scrolled, a comment half written. The list
is the way to switch between them.

A Claude session gets a pane in the same place. It shows a page of this app that
draws the session's terminal (see terminal.py); the session itself runs on the
app's server, so the pane can come and go without disturbing it.

The left view only ever shows this app. The page script asks for a pull request
by trying to go to an address under /shell/, which this window answers itself
and never lets the page reach. That needs no plumbing in the page beyond a link.

The panes are a browser of their own, with their own sign-in to GitHub. Its
cookies are kept under the data directory, which never leaves this machine.

This module needs Qt's web view, which is a large optional extra. Nothing else in
the app imports it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QByteArray, QEvent, QRect, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QColor, QCursor, QDesktopServices, QIcon, QKeySequence, QShortcut
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QMainWindow,
    QProgressBar,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QToolBar,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

APP_NAME = "Review Docket"
LIST_SHARE = 0.42          # how much of the window the list takes until the divider is moved
KEEP_OPEN = 12             # how many pull requests keep a pane, unless the configuration says otherwise
SHOW_PATH = "/shell/show"  # the page "goes" here to ask for a pull request; see ListPage
CLOSE_PATH = "/shell/close"  # a terminal's page "goes" here to have its pane closed; see TerminalPage
TERMINAL_PATH = re.compile(r"/session/[0-9a-f-]{36}/terminal")      # the page that draws a session's terminal
OTHER = "(other)"          # the pane for anything that is not one pull request's own
ICON = Path(__file__).parent / "static" / "icon.svg"
# What an empty view shows before its page has drawn anything, by side and by the desktop's
# light or dark setting. Each is the colour the page itself is about to be (this app's own
# background; GitHub's), so that a page coming in is a change of content and not a flash.
BLANK = {
    "list": {"light": "#eef1f5", "dark": "#1a1f26"},
    "github": {"light": "#ffffff", "dark": "#0d1117"},
}
# A terminal is dark or light by the app's setting, whatever the desktop is.
TERMINAL_BLANK = {"dark": "#12161c", "light": "#fbfcfd"}
# What each kind of view is called when its zoom changes.
SIDES = {"list": "The list", "github": "GitHub", "claude": "Claude"}
# The sizes a browser steps through when you zoom, as fractions of the page's own size.
ZOOM_STEPS = (0.25, 0.33, 0.5, 0.67, 0.75, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0, 5.0)

# Tells the page script it is inside this window, so it asks for panes here and not for a pop-up.
IN_DESKTOP = "window.reviewDocketDesktop = true;"

WELCOME = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>GitHub</title>
<style>
  :root { color-scheme: light dark; }
  body { margin: 0; min-height: 100vh; display: grid; place-content: center; padding: 2rem;
         font: 15px/1.5 system-ui, sans-serif; background: Canvas; color: CanvasText; }
  main { max-width: 34rem; }
  h1 { font-size: 1.35rem; margin: 0 0 0.6rem; }
  p { margin: 0 0 0.8rem; }
  .fine { opacity: 0.7; }
</style></head>
<body><main>
  <h1>GitHub opens here</h1>
  <p>Choose <strong>GitHub</strong> on any row of the list, or press <strong>g</strong>, and that pull request
     loads in this pane. Each pull request keeps a pane of its own: come back to one and it is as you left it.</p>
  <p>A row's Claude session opens here as well, in a terminal: choose its button, or press <strong>c</strong>.</p>
  <p>These panes keep their own sign-in. If GitHub asks, <a href="https://github.com/login">sign in to GitHub</a>
     here once; it is remembered on this machine.</p>
  <p class="fine">Drag the divider to give either side more room.</p>
</main></body></html>
"""


def same_site(url: str, base: str) -> bool:
    """Say whether `url` is a page of the app served at `base`."""
    there, here = urlparse(url), urlparse(base)
    return (there.scheme, there.hostname, there.port) == (here.scheme, here.hostname, here.port)


def may_show(url: str, base: str) -> bool:
    """Say whether a page may ask for `url` in a pane: GitHub itself, or a page of this app."""
    there = urlparse(url)
    return (there.scheme == "https" and there.hostname == "github.com") or same_site(url, base)


def is_terminal(url: str, base: str) -> bool:
    """Say whether `url` is this app's page for a Claude session's terminal."""
    return same_site(url, base) and TERMINAL_PATH.fullmatch(urlparse(url).path) is not None


def in_desktop_flag() -> QWebEngineScript:
    """The script that tells one of this app's pages it is inside this window."""
    flag = QWebEngineScript()
    flag.setName("review-docket-desktop")
    flag.setSourceCode(IN_DESKTOP)
    flag.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    flag.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    return flag


class ListPage(QWebEnginePage):
    """The list. It stays on this app; everything else it is asked to show goes to a GitHub pane."""

    def __init__(self, profile: QWebEngineProfile, window: DocketWindow, parent=None) -> None:
        super().__init__(profile, parent)
        self._window = window

    def createWindow(self, _kind):  # noqa: N802 (Qt's naming)
        # The page asked for a new window or tab without saying which pull request it is for.
        return self._window.pane(OTHER).page()

    def acceptNavigationRequest(self, url, _kind, is_main_frame):  # noqa: N802
        if not is_main_frame or url.scheme() not in ("http", "https"):
            return True
        address = url.toString()
        if not same_site(address, self._window.base):
            self._window.show_pane(OTHER, address, exact=True)
            return False
        if url.path() == SHOW_PATH:
            # Not a page: the list asking for a pull request. Answer it here and stay where we are.
            self._window.answer(address)
            return False
        return True


class GitHubPage(QWebEnginePage):
    """One pane beside the list. Links that ask for a new tab stay in it: there are no tabs here."""

    def createWindow(self, _kind):  # noqa: N802
        return self


class TerminalPage(QWebEnginePage):
    """A Claude session's terminal. The page is this app's own, and it stays where it is."""

    def __init__(self, profile: QWebEngineProfile, window: DocketWindow, key: str, parent=None) -> None:
        super().__init__(profile, parent)
        self._window = window
        self._key = key

    def createWindow(self, _kind):  # noqa: N802
        # A link Claude printed. It opens beside the list, in the pane for odds and ends.
        return self._window.pane(OTHER).page()

    def acceptNavigationRequest(self, url, _kind, is_main_frame):  # noqa: N802
        if not is_main_frame or url.scheme() not in ("http", "https"):
            return True
        address = url.toString()
        window, key = self._window, self._key
        if not same_site(address, window.base):
            window.show_pane(OTHER, address, exact=True)
            return False
        # The page asking this window for something. Each is done once this request has been
        # answered, because one of them destroys the page that is asking.
        if url.path() == CLOSE_PATH:
            QTimer.singleShot(0, lambda: window.close_pane(key))
            return False
        if url.path() == SHOW_PATH:
            QTimer.singleShot(0, lambda: window.answer(address))
            return False
        return is_terminal(address, window.base)


class DocketWindow(QMainWindow):
    def __init__(self, base: str, data_dir: Path, keep_open: int = KEEP_OPEN, terminal_theme: str = "dark") -> None:
        super().__init__()
        self.base = base
        self.keep_open = max(keep_open, 1)
        self.terminal_theme = terminal_theme if terminal_theme in TERMINAL_BLANK else "dark"
        self._state_path = data_dir / "desktop" / "window.json"
        self.remember = True               # turned off for a self-check, which sets a layout of its own
        self._kept = self._read_state()
        # How far each kind of view is zoomed. The GitHub panes share one size, and the terminals
        # another: a size suits your eyes, not one page.
        kept_zoom = self._kept.get("zoom")
        kept_zoom = kept_zoom if isinstance(kept_zoom, dict) else {}
        self.zoom = {side: _a_zoom(kept_zoom.get(side)) for side in SIDES}
        self._zooming = False              # set while this window changes a zoom itself
        self.setWindowTitle(APP_NAME)

        # One browser profile for every view, kept with the rest of this machine's data.
        self.profile = QWebEngineProfile("review-docket", self)
        self.profile.setPersistentStoragePath(str(data_dir / "desktop" / "profile"))
        self.profile.setCachePath(str(data_dir / "desktop" / "cache"))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)

        # The panes, least recently shown first. The one on show is `self.current`.
        self.panes: dict[str, QWebEngineView] = {}
        self.current: str | None = None
        self.stack = QStackedWidget()
        self.welcome = QWebEngineView()
        self.welcome.setPage(GitHubPage(self.profile, self.welcome))
        self._tint(self.welcome, "github")
        self.welcome.setHtml(WELCOME, QUrl("about:blank"))
        self._keep_zoom(self.welcome, "github")
        self.stack.addWidget(self.welcome)

        self.list = QWebEngineView()
        list_page = ListPage(self.profile, self, self.list)
        list_page.scripts().insert(in_desktop_flag())
        self.list.setPage(list_page)
        self._tint(self.list, "list")
        self.list.loadFinished.connect(lambda _ok: self._tell_list())
        self._keep_zoom(self.list, "list")

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.list)
        self.splitter.addWidget(self._github_side())
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.setCentralWidget(self.splitter)

        for keys, steps in (("Ctrl++", 1), ("Ctrl+=", 1), ("Ctrl+-", -1), ("Ctrl+0", 0)):
            QShortcut(QKeySequence(keys), self, lambda steps=steps: self.step_zoom(steps))
        # Follow the desktop if it goes from light to dark, or back, while the window is open.
        QApplication.styleHints().colorSchemeChanged.connect(lambda _scheme: self._tint_all())

        self._restore()
        self._refresh_bar()
        self.list.setUrl(QUrl(base))

    # ------------------------------------------------------------- panes

    def view(self) -> QWebEngineView:
        """The view on show beside the list: a pane, or the welcome page before any is opened."""
        return self.panes[self.current] if self.current in self.panes else self.welcome

    def side(self) -> str:
        """What is on show beside the list: 'github', or 'claude' for a session's terminal."""
        return self.view().property("side") or "github"

    def pane(self, key: str, side: str = "github") -> QWebEngineView:
        """The pane kept for `key`, made if need be, and brought to the front.

        `side` says what a new pane is for: GitHub, or a Claude session's terminal.
        """
        view = self.panes.get(key)
        if view is None:
            view = QWebEngineView()
            if side == "claude":
                page = TerminalPage(self.profile, self, key, view)
                page.scripts().insert(in_desktop_flag())
                # Copying out of the terminal and pasting into it both go through the page's script.
                page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanPaste, True)
            else:
                page = GitHubPage(self.profile, view)
            # GitHub's "copy" buttons write to the clipboard from script, and so does the terminal.
            page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)
            view.setPage(page)
            self._tint(view, side)
            self._keep_zoom(view, side)
            view.urlChanged.connect(lambda _url, view=view: self._refresh_bar() if view is self.view() else None)
            view.loadFinished.connect(lambda _ok, view=view: self._refresh_bar() if view is self.view() else None)
            view.loadStarted.connect(lambda view=view: self._loading(view, 1))
            view.loadProgress.connect(lambda percent, view=view: self._loading(view, percent))
            view.loadFinished.connect(lambda _ok, view=view: self._loading(view, 100))
            self.stack.addWidget(view)
        else:
            del self.panes[key]
        self.panes[key] = view              # most recently shown goes last
        self.current = key
        self.stack.setCurrentWidget(view)
        self._trim()
        self._refresh_bar()
        self._tell_list()
        return view

    def show_pane(self, key: str, address: str, *, exact: bool = False) -> None:
        """Show the pane for a pull request or a session, loading `address` only if the pane is new.

        A pane that already exists is shown as it was left; that is the point of keeping it.
        `exact` is for a link to one particular comment, which should be gone to even so.
        """
        side = "claude" if is_terminal(address, self.base) else "github"
        fresh = key not in self.panes
        view = self.pane(key, side)
        if fresh or (exact and view.url().toString() != address):
            view.setUrl(QUrl(address))
        if side == "claude":
            view.setFocus()        # a terminal is for typing in: the keys go to it at once

    def answer(self, address: str) -> None:
        """Do what a page asked by "going" to /shell/show: show something beside the list."""
        asked = parse_qs(urlparse(address).query)
        to = asked.get("to", [""])[0]
        if may_show(to, self.base):
            self.show_pane(asked.get("id", [""])[0] or to, to, exact=asked.get("exact", [""])[0] == "1")

    def close_pane(self, key: str | None = None) -> None:
        """Close a pane and forget what was open in it. With no key, the one on show."""
        key = self.current if key is None else key
        view = self.panes.pop(key, None)
        if view is None:
            return
        if key == self.current:
            self.current = next(reversed(self.panes), None)      # fall back to the one shown before it
            self.stack.setCurrentWidget(self.view())
        self.stack.removeWidget(view)
        _discard(view)
        self._refresh_bar()
        self._tell_list()

    def _trim(self) -> None:
        """Close the panes not shown for longest, once there are more than we keep."""
        for key in [key for key in self.panes if key != self.current][: max(len(self.panes) - self.keep_open, 0)]:
            view = self.panes.pop(key)
            self.stack.removeWidget(view)
            _discard(view)

    def _tell_list(self) -> None:
        """Let the list mark which pull requests have a pane, and which one is on show."""
        script = f"window.reviewDocketPanes && window.reviewDocketPanes({json.dumps(self.current)}, {json.dumps(list(self.panes))})"
        self.list.page().runJavaScript(script)

    # ------------------------------------------- while a page comes in

    def _tint(self, view: QWebEngineView, side: str) -> None:
        """Have an empty view show the colour its page is about to be, not a white sheet."""
        view.setProperty("side", side)
        blank = TERMINAL_BLANK[self.terminal_theme] if side == "claude" else BLANK[side]["dark" if _is_dark() else "light"]
        view.page().setBackgroundColor(QColor(blank))

    def _tint_all(self) -> None:
        for view in (self.list, self.welcome, *self.panes.values()):
            self._tint(view, view.property("side"))

    def _loading(self, view: QWebEngineView, percent: int) -> None:
        """Note how far a pane has got with loading, and show it if that pane is the one on show."""
        view.setProperty("loading", percent)
        if view is self.view():
            self._show_progress()

    def _show_progress(self) -> None:
        percent = self.view().property("loading") if self.current is not None else None
        self.progress.setValue(percent if isinstance(percent, int) and 0 < percent < 100 else 0)

    # -------------------------------------------------------------- zoom

    def _keep_zoom(self, view: QWebEngineView, side: str) -> None:
        """Give a view its side's remembered zoom, keep it there, and notice when you change it."""
        view.setZoomFactor(self.zoom[side])
        # A page can come up at its own size again after loading. Put ours back if it has.
        view.loadFinished.connect(lambda _ok, view=view, side=side: self._apply_zoom(view, side))
        view.page().zoomFactorChanged.connect(lambda factor, view=view, side=side: self._noticed_zoom(view, side, factor))

    def _apply_zoom(self, view: QWebEngineView, side: str) -> None:
        """Bring one view to its side's zoom, if it is not there already."""
        if abs(view.zoomFactor() - self.zoom[side]) > 0.004:
            self._zooming = True
            try:
                view.setZoomFactor(self.zoom[side])
            finally:
                self._zooming = False

    def _noticed_zoom(self, view: QWebEngineView, side: str, factor: float) -> None:
        """A view's zoom changed without the keys below: Ctrl and the wheel, or a pinch."""
        if self._zooming or view.page().isLoading():
            return        # our own doing, or a page settling as it loads: not a choice of yours
        self._set_zoom(side, factor)

    def zoom_side(self) -> str:
        """What the zoom keys act on: the list if you last clicked or typed in it, else what is beside it."""
        focused = QApplication.focusWidget()
        if focused is not None and (focused is self.list or self.list.isAncestorOf(focused)):
            return "list"
        return self.side()

    def step_zoom(self, steps: int, side: str | None = None) -> None:
        """Zoom one side a step in (1) or out (-1), or back to the page's own size (0)."""
        side = side or self.zoom_side()
        now = self.zoom[side]
        if steps == 0:
            wanted = 1.0
        elif steps > 0:
            wanted = next((step for step in ZOOM_STEPS if step > now + 0.004), ZOOM_STEPS[-1])
        else:
            wanted = next((step for step in reversed(ZOOM_STEPS) if step < now - 0.004), ZOOM_STEPS[0])
        self._set_zoom(side, wanted)

    def _set_zoom(self, side: str, factor: float) -> None:
        """Make `factor` the zoom of a whole side, remember it, and say what it now is."""
        factor = _a_zoom(factor)
        changed = abs(factor - self.zoom[side]) > 0.004
        self.zoom[side] = factor
        for view in (self.list, self.welcome, *self.panes.values()):
            if view.property("side") == side:
                self._apply_zoom(view, side)
        if changed:
            self._save_state(layout=False)
            QToolTip.showText(QCursor.pos(), f"{SIDES[side]}: {round(factor * 100)}%", self, QRect(), 1500)

    # ------------------------------------------------- the strip above

    def _github_side(self) -> QWidget:
        """The panes under a strip with what a browser tab would have given: back, forward, reload."""
        bar = self.bar = QToolBar()
        bar.setMovable(False)
        style = self.style()

        def action(text: str, tip: str, run, icon=None, keys=None) -> QAction:
            made = QAction(style.standardIcon(icon), text, self) if icon else QAction(text, self)
            made.setToolTip(tip)
            made.triggered.connect(run)
            if keys:
                made.setShortcut(QKeySequence(keys))
                made.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
                self.addAction(made)
            bar.addAction(made)
            return made

        self.back = action("Back", "Back (Alt+Left)", lambda: self.view().back(),
                           QStyle.StandardPixmap.SP_ArrowBack, Qt.Modifier.ALT | Qt.Key.Key_Left)
        self.forward = action("Forward", "Forward (Alt+Right)", lambda: self.view().forward(),
                              QStyle.StandardPixmap.SP_ArrowForward, Qt.Modifier.ALT | Qt.Key.Key_Right)
        self.reload = action("Reload", "Reload (F5)", lambda: self.view().reload(),
                             QStyle.StandardPixmap.SP_BrowserReload, Qt.Key.Key_F5)

        # Where the pane is, to read and to copy. It is not a place to type: the list is how you get around.
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        self.address.setFrame(False)
        self.address.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.address.setStyleSheet("background: transparent; padding: 0 8px;")
        self.address.setAccessibleName("Address of the page in the GitHub pane")
        bar.addWidget(self.address)

        self.outside = action("Open in browser", "Open this page in your usual browser", self._open_outside)
        self.close_action = action(
            "Close pane",
            "Close this pull request's pane (Ctrl+W). What you had open in it is forgotten.",
            lambda: self.close_pane(),
            keys=Qt.Modifier.CTRL | Qt.Key.Key_W,
        )

        # A line under the strip that fills as the pane on show loads. It keeps its place when idle,
        # so nothing below it jumps.
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        self.progress.setStyleSheet(
            "QProgressBar { border: 0; background: transparent; } QProgressBar::chunk { background: palette(highlight); }"
        )
        self.progress.setAccessibleName("How far the GitHub pane has loaded")

        side = QWidget()
        layout = QVBoxLayout(side)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(bar)
        layout.addWidget(self.progress)
        layout.addWidget(self.stack, 1)
        return side

    def _refresh_bar(self) -> None:
        """Make the strip describe the pane on show.

        A terminal has no use for it: its page carries its own bar, with its own ways out.
        The strip is put away, and its keys with it, so that Ctrl+W, F5 and the Alt arrows
        reach Claude Code like any other key.
        """
        view = self.view()
        terminal = self.side() == "claude"
        on_a_pane = self.current is not None and not terminal
        self.bar.setVisible(not terminal)
        self.back.setEnabled(on_a_pane and view.history().canGoBack())
        self.forward.setEnabled(on_a_pane and view.history().canGoForward())
        self.reload.setEnabled(on_a_pane)
        self.outside.setEnabled(on_a_pane)
        self.close_action.setEnabled(on_a_pane)
        url = view.url()
        shown = url.toString() if on_a_pane and url.scheme() in ("http", "https") else ""
        self.address.setText(shown)
        self.address.setCursorPosition(0)        # show the start of a long address, not its tail
        self.address.setToolTip(shown)
        self._show_progress()

    def _open_outside(self) -> None:
        url = self.view().url()
        if url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)

    # ----------------------------- remembering the layout and the zoom

    def _read_state(self) -> dict:
        try:
            kept = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return kept if isinstance(kept, dict) else {}

    def _restore(self) -> None:
        try:
            geometry = QByteArray.fromBase64(self._kept["geometry"].encode())
            sizes = [int(size) for size in self._kept["splitter"]]
        except (KeyError, TypeError, ValueError, AttributeError):
            sizes = None
        if sizes and len(sizes) == 2 and min(sizes) > 0 and self.restoreGeometry(geometry):
            self.splitter.setSizes(sizes)
            return
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(int(screen.width() * 0.92), int(screen.height() * 0.9))
        self.splitter.setSizes([int(self.width() * LIST_SHARE), int(self.width() * (1 - LIST_SHARE))])

    def _save_state(self, *, layout: bool) -> None:
        """Write down the zoom, and with `layout` the window's size and the divider's place as well.

        The zoom is saved the moment it changes, so that it survives the window being killed.
        The layout is only read off the window when it closes.
        """
        if not self.remember:
            return
        state = {**self._kept, "zoom": dict(self.zoom)}
        if layout:
            state["geometry"] = bytes(self.saveGeometry().toBase64()).decode()
            state["splitter"] = self.splitter.sizes()
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps(state), encoding="utf-8")
        except OSError:
            return        # not being remembered is no reason to stop working, or to refuse to close
        self._kept = state

    def closeEvent(self, event) -> None:  # noqa: N802
        self._save_state(layout=True)
        super().closeEvent(event)

    def release(self) -> None:
        """Let go of every page before the browser profile they belong to. Qt insists on that order."""
        for view in (self.list, self.welcome, *self.panes.values()):
            page = view.page()
            view.setPage(None)
            page.deleteLater()
        self.panes.clear()
        self.current = None
        # Carry the deletions out now, not whenever the event loop next turns: by then the profile may be gone.
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


def _is_dark() -> bool:
    """Say whether the desktop is set to dark. Where Qt cannot tell, go by the colours it was given."""
    scheme = QApplication.styleHints().colorScheme()
    if scheme == Qt.ColorScheme.Unknown:
        return QApplication.palette().window().color().lightness() < 128
    return scheme == Qt.ColorScheme.Dark


def _a_zoom(value) -> float:
    """A zoom worth keeping: a number within what the browser allows, or the page's own size."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not ZOOM_STEPS[0] <= value <= ZOOM_STEPS[-1]:
        return 1.0
    return round(float(value), 2)


def _discard(view: QWebEngineView) -> None:
    """Destroy a pane's page and then the pane."""
    page = view.page()
    view.setPage(None)
    page.deleteLater()
    view.deleteLater()


def run(
    base: str, data_dir: Path, *, keep_open: int = KEEP_OPEN, terminal_theme: str = "dark", check: Path | None = None
) -> int:
    """Open the window and stay until it is closed.

    `check` is for testing the window without a person: it loads the list, opens the
    first public pull request beside it the way a click would, saves a picture of the
    window to that path, prints what it found, and quits.
    """
    app = QApplication.instance() or QApplication(["review-docket"])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("review-docket")       # matches the launcher's file name, so the desktop pairs them
    app.setWindowIcon(QIcon(str(ICON)))
    window = DocketWindow(base, data_dir, keep_open, terminal_theme)
    window.show()
    if check is not None:
        _check(app, window, check)
    code = app.exec()
    window.release()
    return code


def _check(app: QApplication, window: DocketWindow, picture: Path) -> None:
    found: dict = {"list_loaded": False, "github_address": "", "opened_beside": False}
    click = """
        (() => {
          const link = document.querySelector('.row a.out[data-beside][href^="https://github.com/"]');
          if (!link) return "no public row";
          link.click();
          return link.href;
        })()
    """

    def finish() -> None:
        found["opened_beside"] = window.current is not None
        found["github_address"] = window.view().url().toString()
        found["github_title"] = window.view().title()
        found["sizes"] = window.splitter.sizes()
        window.grab().save(str(picture))

        def report(marked) -> None:
            found["row_marked"] = marked
            print(json.dumps(found))
            window.close()
            app.quit()

        window.list.page().runJavaScript("document.querySelectorAll('.row.is-beside.is-cursor').length", report)

    def clicked(result) -> None:
        found["clicked"] = result
        QTimer.singleShot(9000, finish)        # long enough for GitHub to answer and draw

    # A window of an ordinary size, whatever screen (or none) this runs on. It is not your layout to keep.
    window.remember = False
    window.resize(1680, 1000)
    window.splitter.setSizes([int(1680 * LIST_SHARE), int(1680 * (1 - LIST_SHARE))])

    def list_loaded(ok: bool) -> None:
        if found["list_loaded"]:
            return
        found["list_loaded"] = ok
        QTimer.singleShot(1200, lambda: window.list.page().runJavaScript(click, clicked))

    window.list.loadFinished.connect(list_loaded)
    QTimer.singleShot(40000, lambda: (print(json.dumps({**found, "timed_out": True})), app.quit()))
