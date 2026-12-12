"""Review Docket as a desktop window: the list on the left, a pull request's tabs on the right.

GitHub does not allow its pages inside another page, so a browser tab cannot show
the list and a pull request side by side. A window of our own can. It holds
browser views side by side; GitHub is the whole page of the one on the right, not
a frame inside the list, so GitHub's rule does not come into it.

Every pull request you open has tabs of its own beside the list: its page on
GitHub, its Claude review once one has started, and its details. Each tab is a pane
that is kept, and only one is shown at a time. Going back to a pull request shows
the tab you left it on, exactly as you left it: where you were on GitHub, how far
you had scrolled, a comment half written. The list is the way to switch between
pull requests, and the tabs between one pull request's views.

A Claude tab shows a page of this app that draws a Claude session's terminal (see
terminal.py), or, while the review's first pass is still running, what that pass
is doing. The session itself runs on the app's server, so the pane can come and
go without disturbing it. A Details tab shows this app's own page about the
pull request.

The left view only ever shows this app. A page asks for a pull request, or for
anything else of this window, by trying to go to an address under /shell/, which
the window answers itself and never lets the page reach. That needs no plumbing
in the page beyond a link.

The panes are a browser of their own, with their own sign-in to GitHub. Its
cookies are kept under the data directory, which never leaves this machine.

This module needs Qt's web view, which is a large optional extra. Nothing else in
the app imports it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from PySide6.QtCore import QByteArray, QEvent, QPointF, QRect, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QAction, QColor, QCursor, QDesktopServices, QIcon, QKeySequence, QPainter, QPalette, QPen, QPixmap, QPolygonF, QShortcut,
)
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QTabBar,
    QToolBar,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from . import launcher

APP_NAME = "Review Docket"
LIST_SHARE = 0.42          # how much of the window the list takes until the divider is moved
KEEP_OPEN = 12             # how many pull requests keep their tabs, unless the configuration says otherwise
KEPT_TABS = 400            # how many pull requests' last tabs are remembered from one run to the next
# What a page "goes" to when it wants something of this window; see DocketWindow.answer.
SHELL = "/shell/"
ROW_PATH = "/shell/row"            # show a pull request beside the list, on one of its tabs
TABS_PATH = "/shell/tabs"          # which review a pull request has, and so whether it has a Claude tab
CLOSE_PATH = "/shell/close"        # put away the pane of the page that asks: a terminal that has been ended
CHANGED_PATH = "/shell/changed"    # the page changed something that this app's other pages may be showing
SESSION_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
OTHER = "(other)"          # the pane for anything that is not one pull request's own
# A pull request's tabs, in the order they are shown, and what each is called. A pull request
# that has not been opened before starts on the first.
TABS = {"github": "GitHub", "claude": "Claude", "details": "Details"}
FIRST_TAB = next(iter(TABS))
# Two of the tabs went by other names for their first day. What that day's window wrote down still counts.
ONCE_CALLED = {"history": "details", "review": "claude"}
# Each tab holds its own kind of page, and each kind has a zoom of its own and a colour while it
# is empty. What an empty view shows before its page has drawn anything, by kind and by the desktop's
# light or dark setting. Each is the colour the page itself is about to be (this app's own
# background; GitHub's), so that a page coming in is a change of content and not a flash.
BLANK = {
    "list": {"light": "#eef1f5", "dark": "#1a1f26"},
    "github": {"light": "#ffffff", "dark": "#0d1117"},
    "details": {"light": "#eef1f5", "dark": "#1a1f26"},
}
# A terminal is dark or light by the app's setting, whatever the desktop is.
TERMINAL_BLANK = {"dark": "#12161c", "light": "#fbfcfd"}
# What each kind of view is called when its zoom changes.
SIDES = {"list": "The list", **TABS}
# The sizes a browser steps through when you zoom, as fractions of the page's own size.
ZOOM_STEPS = (0.25, 0.33, 0.5, 0.67, 0.75, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0, 5.0)

# Tells a page of this app that it is inside this window, so that it asks for tabs here and not for
# a pop-up. The page is also marked for its stylesheet the moment it has a root to mark, which is
# before anything is drawn: what the window does not want shown never flashes up.
IN_DESKTOP = """
window.reviewDocketDesktop = true;
new MutationObserver((changes, watching) => {
  if (!document.documentElement) return;
  document.documentElement.classList.add("in-desktop");
  watching.disconnect();
}).observe(document, { childList: true });
"""

WELCOME = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Review Docket</title>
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
  <h1>Pull requests open here</h1>
  <p>Choose a pull request's title in the list, or press <strong>Enter</strong> on its row, and it opens in
     this pane with tabs of its own: <strong>GitHub</strong>, <strong>Claude</strong> once a Claude review
     has started, and <strong>Details</strong>.</p>
  <p>Each pull request comes back on the tab you left it on, and each tab is kept as you left it.</p>
  <p>The GitHub tabs keep their own sign-in. If GitHub asks, <a href="https://github.com/login">sign in to
     GitHub</a> here once; it is remembered on this machine.</p>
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


def in_desktop_flag() -> QWebEngineScript:
    """The script that tells one of this app's pages it is inside this window."""
    flag = QWebEngineScript()
    flag.setName("review-docket-desktop")
    flag.setSourceCode(IN_DESKTOP)
    flag.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    flag.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    return flag


class ListPage(QWebEnginePage):
    """The list. It stays on this app; everything else it is asked to show goes beside it."""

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
            self._window.show_other(address)
            return False
        if url.path().startswith(SHELL):
            # Not a page: the list asking this window for something. Answer it here and stay where we are.
            self._window.answer(address)
            return False
        return True


class GitHubPage(QWebEnginePage):
    """A pull request's GitHub tab. Links that ask for a new browser tab stay in it."""

    def createWindow(self, _kind):  # noqa: N802
        return self


class AppPage(QWebEnginePage):
    """A page of this app in a pane beside the list: a pull request's details, or a Claude session's terminal.

    It is not a browser. It stays on the page it was made for, and anything else it
    is pointed at is shown where that belongs.
    """

    def __init__(self, profile: QWebEngineProfile, window: DocketWindow, key: str, home: str, parent=None) -> None:
        super().__init__(profile, parent)
        self._window = window
        self._key = key
        self._home = home          # the path of the page it was made for

    def createWindow(self, _kind):  # noqa: N802
        # A link that asks for a new tab, such as one Claude printed. It opens in the pane for odds and ends.
        return self._window.pane(OTHER).page()

    def acceptNavigationRequest(self, url, _kind, is_main_frame):  # noqa: N802
        if not is_main_frame or url.scheme() not in ("http", "https"):
            return True
        address = url.toString()
        window, key = self._window, self._key
        if not same_site(address, window.base):
            window.show_other(address)
            return False
        if url.path().startswith(SHELL):
            # The page asking this window for something. It is done once this request has been
            # answered, because one of the things a page can ask for destroys the page that asks.
            QTimer.singleShot(0, lambda: window.answer(address, key))
            return False
        return url.path() == self._home        # itself again, as when it reloads


class DocketWindow(QMainWindow):
    def __init__(self, base: str, data_dir: Path, keep_open: int = KEEP_OPEN, terminal_theme: str = "dark") -> None:
        super().__init__()
        self.base = base
        self.keep_open = max(keep_open, 1)
        self.terminal_theme = terminal_theme if terminal_theme in TERMINAL_BLANK else "dark"
        self._state_path = data_dir / "desktop" / "window.json"
        self.remember = True               # turned off for a self-check, which sets a layout of its own
        self._kept = self._read_state()
        # How far each kind of view is zoomed. The GitHub tabs share one size, the terminals another,
        # and the details a third: a size suits your eyes, not one page.
        kept_zoom = self._kept.get("zoom")
        kept_zoom = {ONCE_CALLED.get(side, side): zoom for side, zoom in kept_zoom.items()} if isinstance(kept_zoom, dict) else {}
        self.zoom = {side: _a_zoom(kept_zoom.get(side)) for side in SIDES}
        if "details" not in kept_zoom:
            self.zoom["details"] = self.zoom["list"]       # both are this app's own pages: they start alike
        # The tab each pull request was last on, least recently shown first. One left on the
        # first tab needs no remembering.
        kept_tabs = self._kept.get("tabs")
        kept_tabs = kept_tabs if isinstance(kept_tabs, dict) else {}
        kept_tabs = {row: ONCE_CALLED.get(tab, tab) for row, tab in kept_tabs.items() if isinstance(tab, str)}
        self.last_tab: dict[str, str] = {row: tab for row, tab in kept_tabs.items() if tab in TABS and tab != FIRST_TAB}
        # The session each pull request's Claude tab shows. One with no review has no such tab.
        self.review: dict[str, str] = {}
        self._zooming = False              # set while this window changes a zoom itself
        self.setWindowTitle(APP_NAME)

        # One browser profile for every view, kept with the rest of this machine's data.
        self.profile = QWebEngineProfile("review-docket", self)
        self.profile.setPersistentStoragePath(str(data_dir / "desktop" / "profile"))
        self.profile.setCachePath(str(data_dir / "desktop" / "cache"))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)

        # The panes, least recently shown first: one for each tab that has been opened, and one
        # for odds and ends. `self.current` is the one on show, and `self.row` the pull request
        # it belongs to, whose tabs are the ones above it.
        self.panes: dict[str, QWebEngineView] = {}
        self.current: str | None = None
        self.row: str | None = None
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
        self._refresh_tabs()
        self._refresh_bar()
        self.list.setUrl(QUrl(base))
        # The keyboard starts with the list, where its keys are. Left to itself, Qt gives it to the
        # first thing that can take it, which is the address in the strip.
        self.list.setFocus()

    # ------------------------------------------------------------- panes

    def view(self) -> QWebEngineView:
        """The view on show beside the list: a pane, or the welcome page before any is opened."""
        return self.panes[self.current] if self.current in self.panes else self.welcome

    def side(self) -> str:
        """The kind of page on show beside the list: 'github', 'claude' for a terminal, or 'details'."""
        return self.view().property("side") or "github"

    def tab(self) -> str | None:
        """The tab on show, of the pull request on show. None when nothing of a pull request's is."""
        return self.view().property("tab") if self.current in self.panes else None

    def tabs_of(self, row: str | None) -> list[str]:
        """The tabs a pull request has. Claude is among them only once it has a review."""
        if row is None:
            return []
        return [tab for tab in TABS if tab != "claude" or row in self.review]

    def show_row(self, row: str, tab: str | None = None, *, address: str | None = None, exact: bool = False) -> None:
        """Show a pull request beside the list: on `tab`, or with none named on the tab it was last on.

        A tab that is already open is shown as it was left; that is the point of
        keeping it. `exact` with an `address` is for a link to one particular
        comment on GitHub, which is gone to even so.
        """
        asked = tab in TABS
        if not asked:
            tab = self.last_tab.get(row, FIRST_TAB)
        if tab == "claude" and row not in self.review:
            tab = FIRST_TAB                # it has no review to show, or has one no longer
        place = quote(row, safe="")
        if tab == "claude":
            key, home = f"claude:{self.review[row]}", f"{self.base}/session/{self.review[row]}/terminal"
        elif tab == "details":
            key, home = f"details:{row}", f"{self.base}/pr/{place}"
        else:
            # The app's own way to the pull request: it sends the pane on to GitHub.
            key, home = f"github:{row}", f"{self.base}/pr/{place}/github"
        fresh = key not in self.panes
        view = self.pane(key, tab, row=row, tab=tab, home=home)
        if tab == "github" and exact and address:
            if view.url().toString() != address:
                view.setUrl(QUrl(address))
        elif fresh:
            view.setUrl(QUrl(home))
        if asked and tab == "claude":
            view.setFocus()        # a terminal is for typing in: asked for by name, the keys go to it at once

    def show_other(self, address: str) -> None:
        """Show a page that is no pull request's own: a link followed out of the list or a terminal."""
        view = self.pane(OTHER)
        if view.url().toString() != address:
            view.setUrl(QUrl(address))

    def pane(
        self, key: str, side: str = "github", *, row: str | None = None, tab: str | None = None, home: str | None = None
    ) -> QWebEngineView:
        """The pane kept under `key`, made if need be, and brought to the front.

        `side` says what kind of page a new pane holds; `row` and `tab` whose tab it
        is, if it is one; `home` the address of this app's page it is made for.
        """
        view = self.panes.get(key)
        if view is None:
            view = QWebEngineView()
            if side == "github":
                page = GitHubPage(self.profile, view)
            else:
                page = AppPage(self.profile, self, key, QUrl(home).path(), view)
                page.scripts().insert(in_desktop_flag())
            if side == "claude":
                # Copying out of the terminal and pasting into it both go through the page's script.
                page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanPaste, True)
            # GitHub's "copy" buttons write to the clipboard from script, and so does the terminal.
            page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)
            view.setPage(page)
            view.setProperty("row", row)
            view.setProperty("tab", tab)
            view.setProperty("home", home)        # where it started, and where Home takes it back to
            self._tint(view, side)
            self._keep_zoom(view, side)
            view.urlChanged.connect(lambda _url, view=view: self._refresh_bar() if view is self.view() else None)
            view.loadFinished.connect(lambda _ok, view=view: self._refresh_bar() if view is self.view() else None)
            view.loadStarted.connect(lambda view=view: self._loading(view, 1))
            view.loadProgress.connect(lambda percent, view=view: self._loading(view, percent))
            view.loadFinished.connect(lambda _ok, view=view: self._loading(view, 100))
            self.stack.addWidget(view)
            self.panes[key] = view
        self._front(key)
        return view

    def _front(self, key: str) -> None:
        """Bring a pane to the front, and have everything around it say so."""
        view = self.panes.pop(key)
        self.panes[key] = view              # most recently shown goes last
        self.current = key
        self.row = view.property("row")
        self.stack.setCurrentWidget(view)
        if self.row is not None:
            self._remember_tab(self.row, view.property("tab"))
        self._trim()
        self._refresh_tabs()
        self._refresh_bar()
        self._tell_list()

    def _remember_tab(self, row: str, tab: str) -> None:
        """Note the tab a pull request is on, so that it comes back on it: later in this run, or in the next."""
        was = self.last_tab.pop(row, FIRST_TAB)
        if tab != FIRST_TAB:
            self.last_tab[row] = tab        # most recently shown goes last
        for longest_unseen in list(self.last_tab)[: max(len(self.last_tab) - KEPT_TABS, 0)]:
            del self.last_tab[longest_unseen]
        if was != tab:
            self._save_state(layout=False)

    def learn(self, row: str, session: str) -> None:
        """Take a page's word for which review a pull request has, or that it has none.

        Its Claude tab comes and goes with this. A review whose terminal is open here
        is left where it is whatever is said: a newer review may have taken its
        place on the row, but this is the one you are in the middle of.
        """
        session = session if SESSION_ID.fullmatch(session or "") else ""
        shown = self.review.get(row, "")
        if session == shown or (shown and f"claude:{shown}" in self.panes):
            return
        if session:
            self.review[row] = session
        else:
            del self.review[row]
        if row == self.row:
            self._refresh_tabs()

    def answer(self, address: str, asker: str | None = None) -> None:
        """Do what a page asked for by "going" to an address under /shell/.

        `asker` is the pane the page is in. The list is in none.
        """
        url = urlparse(address)
        asked = {name: values[-1] for name, values in parse_qs(url.query, keep_blank_values=True).items()}
        row = asked.get("id", "")[:300]
        if url.path == CHANGED_PATH:
            self._pass_on(asker)
        elif url.path == CLOSE_PATH:
            if asker is not None:
                self.close_pane(asker)
        elif not row:
            return
        elif url.path == TABS_PATH:
            self.learn(row, asked.get("session", ""))
        elif url.path == ROW_PATH:
            tab = asked.get("tab") or None
            session = asked.get("session")
            if tab == "claude" and session and SESSION_ID.fullmatch(session):
                self.review[row] = session        # a review asked for by name is the one to show
            elif session is not None:
                self.learn(row, session)
            github = asked.get("github", "")
            self.show_row(
                row, tab, address=github if may_show(github, self.base) else None, exact=asked.get("exact") == "1"
            )

    def close_pane(self, key: str) -> None:
        """Close one pane and forget what was open in it.

        If it was on show, another tab of the same pull request takes its place:
        GitHub if that is open, and its details if not.
        """
        view = self.panes.pop(key, None)
        if view is None:
            return
        row, on_show = view.property("row"), key == self.current
        if not on_show:
            self._discard(view)
            self._tell_list()
            return
        typing_there = self._has_keyboard(view)
        if row is None:
            self._show_last()
        else:
            self.show_row(row, FIRST_TAB if f"{FIRST_TAB}:{row}" in self.panes else "details")
        self._discard(view, typing_there)

    def close_row(self) -> None:
        """Close every tab of the pull request on show, and go back to what was shown before it.

        A review in a terminal carries on without its pane, and is there to come back to.
        """
        if self.current is None:
            return
        mine = self.row or self.current
        going = [self.panes.pop(key) for key, view in list(self.panes.items()) if (view.property("row") or key) == mine]
        typing_there = any(self._has_keyboard(view) for view in going)
        self._show_last()
        for view in going:
            self._discard(view, typing_there)

    def _has_keyboard(self, view: QWebEngineView) -> bool:
        """Say whether a view, or the page inside it, is where typing goes at the moment."""
        focused = QApplication.focusWidget()
        return focused is not None and (focused is view or view.isAncestorOf(focused))

    def _discard(self, view: QWebEngineView, typing_there: bool = False) -> None:
        """Take a pane that is no longer kept out of the window and destroy it.

        `typing_there` says the keyboard was in it. Left to itself, Qt passes the keyboard on
        from a view that goes away as the Tab key would, and a page handed it that way puts
        it in its first box: the list's search, as like as not. It goes to what is now on show.
        """
        if typing_there:
            self.view().setFocus()
        self.stack.removeWidget(view)
        _discard(view)

    def _show_last(self) -> None:
        """Show the pane that was shown most recently, or the welcome page when none is left."""
        key = next(reversed(self.panes), None)
        if key is not None:
            self._front(key)
            return
        self.current = self.row = None
        self.stack.setCurrentWidget(self.welcome)
        self._refresh_tabs()
        self._refresh_bar()
        self._tell_list()

    def _trim(self) -> None:
        """Close the tabs of the pull requests not shown for longest, once more have tabs than we keep."""
        recent: dict[str, None] = {}
        for key, view in self.panes.items():           # least recently shown first
            whose = view.property("row") or key
            recent.pop(whose, None)
            recent[whose] = None                       # a pull request is as recent as the latest of its tabs
        mine = self.row or self.current
        spare = [whose for whose in recent if whose != mine][: max(len(recent) - self.keep_open, 0)]
        for key in [key for key, view in self.panes.items() if (view.property("row") or key) in spare]:
            self._discard(self.panes.pop(key))

    def _tell_list(self) -> None:
        """Let the list mark the pull request on show, and those with tabs kept open behind it."""
        state = {
            "row": self.row,
            "tab": self.tab(),
            "rows": sorted({view.property("row") for view in self.panes.values() if view.property("row")}),
            "terminals": sorted(key.removeprefix("claude:") for key in self.panes if key.startswith("claude:")),
            "review": self.review.get(self.row) if self.row else None,
        }
        self.list.page().runJavaScript(f"window.reviewDocketPanes && window.reviewDocketPanes({json.dumps(state)})")

    def _pass_on(self, asker: str | None) -> None:
        """Let this app's other pages know that one of them changed something they may be showing."""
        script = "window.reviewDocketChanged && window.reviewDocketChanged()"
        if asker is not None:
            self.list.page().runJavaScript(script)
        for key, view in self.panes.items():
            if key != asker and view.property("tab") == "details":
                view.page().runJavaScript(script)

    # ------------------------------------------- while a page comes in

    def _tint(self, view: QWebEngineView, side: str) -> None:
        """Have an empty view show the colour its page is about to be, not a white sheet."""
        view.setProperty("side", side)
        blank = TERMINAL_BLANK[self.terminal_theme] if side == "claude" else BLANK[side]["dark" if _is_dark() else "light"]
        view.page().setBackgroundColor(QColor(blank))

    def _tint_all(self) -> None:
        for view in (self.list, self.welcome, *self.panes.values()):
            self._tint(view, view.property("side"))
        self.home.setIcon(_house(self.palette().color(QPalette.ColorRole.ButtonText)))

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
        """The panes, under the tabs of the pull request on show and a strip for getting about GitHub.

        The strip has what a browser tab would have given: back, forward, reload, and a way home.
        """
        # The keyboard stays where it was when a tab is chosen with the pointer: with the list, or a page.
        tabs = self.tabbar = QTabBar()
        tabs.setExpanding(False)
        tabs.setDocumentMode(True)
        tabs.setDrawBase(True)
        tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tabs.setAccessibleName("Views of the pull request on show")
        # Plain words with room around them, and a line under the one on show. The colours are the
        # desktop's own, so the tabs are right in light and in dark.
        tabs.setStyleSheet(
            "QTabBar::tab { padding: 7px 18px 5px; margin: 0; border: 0; border-bottom: 2px solid transparent;"
            " background: transparent; color: palette(window-text); }"
            "QTabBar::tab:selected { border-bottom-color: palette(highlight); }"
            "QTabBar::tab:hover:!selected { background: palette(midlight); }"
        )
        tabs.currentChanged.connect(self._tab_chosen)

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
        self.home = action("Home", "Back to this pull request's own page (Alt+Home)", self.go_home,
                           keys=Qt.Modifier.ALT | Qt.Key.Key_Home)
        self.home.setIcon(_house(self.palette().color(QPalette.ColorRole.ButtonText)))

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
            "Close",
            "Close this pull request's tabs (Ctrl+W). What you had open on GitHub is forgotten. "
            "A review in a terminal carries on.",
            self.close_row,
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
        layout.addWidget(tabs)
        layout.addWidget(bar)
        layout.addWidget(self.progress)
        layout.addWidget(self.stack, 1)
        return side

    def _tab_chosen(self, index: int) -> None:
        """A tab was chosen with the pointer: show it, and let the keys follow you over."""
        tab = self.tabbar.tabData(index)
        if self.row is not None and tab in TABS and tab != self.tab():
            self.show_row(self.row, tab)
            self.view().setFocus()

    def _refresh_tabs(self) -> None:
        """Make the tabs those of the pull request on show, with the one on show picked out."""
        wanted = self.tabs_of(self.row)
        bar = self.tabbar
        bar.blockSignals(True)          # this is the window's doing, not a tab being chosen
        try:
            if [bar.tabData(index) for index in range(bar.count())] != wanted:
                while bar.count():
                    bar.removeTab(0)
                for tab in wanted:
                    bar.setTabData(bar.addTab(TABS[tab]), tab)
            if self.tab() in wanted:
                bar.setCurrentIndex(wanted.index(self.tab()))
        finally:
            bar.blockSignals(False)
        bar.setVisible(bool(wanted))

    def _refresh_bar(self) -> None:
        """Make the strip describe the pane on show.

        Only GitHub has a use for it. The details are one page of this app. A terminal's
        page carries its own bar, with its own ways out; there the strip's keys are
        put away with it, so that Ctrl+W, F5 and the Alt arrows reach Claude Code
        like any other key.
        """
        view = self.view()
        side = self.side()
        browsing = self.current is not None and side == "github"
        if side != "github" and self.address.hasFocus():
            # Hiding what holds the keyboard has Qt pass it on as the Tab key would, and a page
            # handed it that way puts it in its first box. Hand it to the page on show instead.
            view.setFocus()
        self.bar.setVisible(side == "github")
        self.back.setEnabled(browsing and view.history().canGoBack())
        self.forward.setEnabled(browsing and view.history().canGoForward())
        self.reload.setEnabled(browsing)
        self.home.setEnabled(browsing and bool(view.property("home")))
        self.outside.setEnabled(browsing)
        self.close_action.setEnabled(self.current is not None and side != "claude")
        url = view.url()
        shown = url.toString() if browsing and url.scheme() in ("http", "https") else ""
        self.address.setText(shown)
        self.address.setCursorPosition(0)        # show the start of a long address, not its tail
        self.address.setToolTip(shown)
        self._show_progress()

    def go_home(self) -> None:
        """Take the GitHub tab on show back to its pull request's own page, wherever it has wandered."""
        view = self.view()
        home = view.property("home")
        if self.side() == "github" and home:
            view.setUrl(QUrl(home))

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
        """Write down the zoom and each pull request's last tab, and with `layout` the window's size
        and the divider's place as well.

        The zoom and the tabs are saved the moment they change, so that they survive the window
        being killed. The layout is only read off the window when it closes.
        """
        if not self.remember:
            return
        state = {**self._kept, "zoom": dict(self.zoom), "tabs": dict(self.last_tab)}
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
        self.current = self.row = None
        # Carry the deletions out now, not whenever the event loop next turns: by then the profile may be gone.
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


def _is_dark() -> bool:
    """Say whether the desktop is set to dark. Where Qt cannot tell, go by the colours it was given."""
    scheme = QApplication.styleHints().colorScheme()
    if scheme == Qt.ColorScheme.Unknown:
        return QApplication.palette().window().color().lightness() < 128
    return scheme == Qt.ColorScheme.Dark


def app_icon() -> QIcon:
    """The app's icon: the full drawing as an SVG, sharp at any size, with a simpler one
    for each small size. Qt uses a small one where the size matches and draws the SVG otherwise."""
    icon = QIcon(str(launcher.ICONS / f"{launcher.NAME}.svg"))
    for size, png in launcher.small_icons().items():
        icon.addFile(str(png), QSize(size, size))
    return icon


def _house(colour: QColor) -> QIcon:
    """A small house, for the way home. Drawn here, in the colour of the words beside it,
    because the picture the style offers under that name is a folder."""
    side = 64
    picture = QPixmap(side, side)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(colour, 5.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    for outline in (
        [(7, 33), (32, 10), (57, 33)],                    # the roof
        [(15, 27), (15, 55), (49, 55), (49, 27)],         # the walls
        [(27, 55), (27, 40), (37, 40), (37, 55)],         # the door
    ):
        painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in outline]))
    painter.end()
    return QIcon(picture)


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
    first public pull request beside it the way a click on its title would, saves a
    picture of the window to that path, prints what it found, and quits.
    """
    app = QApplication.instance() or QApplication(["review-docket"])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName(launcher.NAME)       # matches the launcher's file name, so the desktop pairs them
    app.setWindowIcon(app_icon())
    window = DocketWindow(base, data_dir, keep_open, terminal_theme)
    window.show()
    if check is not None:
        _check(app, window, check)
    code = app.exec()
    window.release()
    return code


def complain(message: str) -> None:
    """Say why the window could not open, in a dialog. Opened from the desktop, nobody sees what it prints."""
    app = QApplication.instance() or QApplication(["review-docket"])
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(app_icon())
    QMessageBox.warning(None, APP_NAME, message)


def _check(app: QApplication, window: DocketWindow, picture: Path) -> None:
    found: dict = {"list_loaded": False, "github_address": "", "opened_beside": False}
    click = """
        (() => {
          const title = document.querySelector('.row[data-url^="https://github.com/"] a.title');
          if (!title) return "no public row";
          title.click();
          return title.closest(".row").dataset.url;
        })()
    """

    def finish() -> None:
        found["opened_beside"] = window.row is not None
        found["tab"] = window.tab()
        found["tabs"] = window.tabs_of(window.row)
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
