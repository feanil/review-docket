"""Review Docket as a desktop window: the list on the left, GitHub on the right.

GitHub does not allow its pages inside another page, so a browser tab cannot show
the list and a pull request side by side. A window of our own can. It holds
browser views side by side; GitHub is the whole page of the one on the right, not
a frame inside the list, so GitHub's rule does not come into it.

Every pull request you open gets a GitHub pane of its own, and only one is shown
at a time. Going back to a pull request shows its pane exactly as you left it:
the tab you were on, how far you had scrolled, a comment half written. The list
is the way to switch between them.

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
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QByteArray, QEvent, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QMainWindow,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

APP_NAME = "Review Docket"
LIST_SHARE = 0.42          # how much of the window the list takes until the divider is moved
KEEP_OPEN = 12             # how many pull requests keep a pane, unless the configuration says otherwise
SHOW_PATH = "/shell/show"  # the page "goes" here to ask for a pull request; see ListPage
OTHER = "(other)"          # the pane for anything that is not one pull request's own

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
    """Say whether the list may ask for `url` in a pane: GitHub itself, or this app's own way there."""
    there = urlparse(url)
    return (there.scheme == "https" and there.hostname == "github.com") or same_site(url, base)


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
            asked = parse_qs(urlparse(address).query)
            to = asked.get("to", [""])[0]
            if may_show(to, self._window.base):
                self._window.show_pane(asked.get("id", [""])[0] or to, to, exact=asked.get("exact", [""])[0] == "1")
            return False
        return True


class GitHubPage(QWebEnginePage):
    """One pane beside the list. Links that ask for a new tab stay in it: there are no tabs here."""

    def createWindow(self, _kind):  # noqa: N802
        return self


class DocketWindow(QMainWindow):
    def __init__(self, base: str, data_dir: Path, keep_open: int = KEEP_OPEN) -> None:
        super().__init__()
        self.base = base
        self.keep_open = max(keep_open, 1)
        self._state_path = data_dir / "desktop" / "window.json"
        self.remember_layout = True        # turned off for a self-check, which sets a layout of its own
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
        self.welcome.setHtml(WELCOME, QUrl("about:blank"))
        self.stack.addWidget(self.welcome)

        self.list = QWebEngineView()
        list_page = ListPage(self.profile, self, self.list)
        flag = QWebEngineScript()
        flag.setName("review-docket-desktop")
        flag.setSourceCode(IN_DESKTOP)
        flag.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        flag.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        list_page.scripts().insert(flag)
        self.list.setPage(list_page)
        self.list.loadFinished.connect(lambda _ok: self._tell_list())

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.list)
        self.splitter.addWidget(self._github_side())
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.setCentralWidget(self.splitter)

        self._restore()
        self._refresh_bar()
        self.list.setUrl(QUrl(base))

    # ------------------------------------------------------------- panes

    def view(self) -> QWebEngineView:
        """The GitHub view on show: a pull request's pane, or the welcome page before any is opened."""
        return self.panes[self.current] if self.current in self.panes else self.welcome

    def pane(self, key: str) -> QWebEngineView:
        """The pane kept for `key`, made if need be, and brought to the front."""
        view = self.panes.get(key)
        if view is None:
            view = QWebEngineView()
            page = GitHubPage(self.profile, view)
            # GitHub's "copy" buttons write to the clipboard from script.
            page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)
            view.setPage(page)
            view.urlChanged.connect(lambda _url, view=view: self._refresh_bar() if view is self.view() else None)
            view.loadFinished.connect(lambda _ok, view=view: self._refresh_bar() if view is self.view() else None)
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
        """Show the pane for a pull request, loading `address` only if the pane is new.

        A pane that already exists is shown as it was left; that is the point of keeping it.
        `exact` is for a link to one particular comment, which should be gone to even so.
        """
        fresh = key not in self.panes
        view = self.pane(key)
        if fresh or (exact and view.url().toString() != address):
            view.setUrl(QUrl(address))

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

    # ------------------------------------------------- the strip above

    def _github_side(self) -> QWidget:
        """The panes under a strip with what a browser tab would have given: back, forward, reload."""
        bar = QToolBar()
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

        side = QWidget()
        layout = QVBoxLayout(side)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(bar)
        layout.addWidget(self.stack, 1)
        return side

    def _refresh_bar(self) -> None:
        """Make the strip describe the pane on show."""
        view = self.view()
        on_a_pane = self.current is not None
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

    def _open_outside(self) -> None:
        url = self.view().url()
        if url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)

    # ------------------------------------------- remembering the layout

    def _restore(self) -> None:
        try:
            kept = json.loads(self._state_path.read_text(encoding="utf-8"))
            geometry = QByteArray.fromBase64(kept["geometry"].encode())
            sizes = [int(size) for size in kept["splitter"]]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            kept = None
        if kept and len(sizes) == 2 and min(sizes) > 0 and self.restoreGeometry(geometry):
            self.splitter.setSizes(sizes)
            return
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(int(screen.width() * 0.92), int(screen.height() * 0.9))
        self.splitter.setSizes([int(self.width() * LIST_SHARE), int(self.width() * (1 - LIST_SHARE))])

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self.remember_layout:
            super().closeEvent(event)
            return
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps({"geometry": bytes(self.saveGeometry().toBase64()).decode(), "splitter": self.splitter.sizes()}),
                encoding="utf-8",
            )
        except OSError:
            pass      # the layout not being remembered is no reason to refuse to close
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


def _discard(view: QWebEngineView) -> None:
    """Destroy a pane's page and then the pane."""
    page = view.page()
    view.setPage(None)
    page.deleteLater()
    view.deleteLater()


def run(base: str, data_dir: Path, *, keep_open: int = KEEP_OPEN, check: Path | None = None) -> int:
    """Open the window and stay until it is closed.

    `check` is for testing the window without a person: it loads the list, opens the
    first public pull request beside it the way a click would, saves a picture of the
    window to that path, prints what it found, and quits.
    """
    app = QApplication.instance() or QApplication(["review-docket"])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("review-docket")
    window = DocketWindow(base, data_dir, keep_open)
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
    window.remember_layout = False
    window.resize(1680, 1000)
    window.splitter.setSizes([int(1680 * LIST_SHARE), int(1680 * (1 - LIST_SHARE))])

    def list_loaded(ok: bool) -> None:
        if found["list_loaded"]:
            return
        found["list_loaded"] = ok
        QTimer.singleShot(1200, lambda: window.list.page().runJavaScript(click, clicked))

    window.list.loadFinished.connect(list_loaded)
    QTimer.singleShot(40000, lambda: (print(json.dumps({**found, "timed_out": True})), app.quit()))
