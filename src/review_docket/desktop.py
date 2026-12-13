"""Review Docket as a desktop window: the list on the left, a pull request's panels on the right.

GitHub does not allow its pages inside another page, so a browser tab cannot show
the list and a pull request side by side. A window of our own can. It holds
browser views side by side; GitHub is the whole page of the one on the right, not
a frame inside the list, so GitHub's rule does not come into it.

Every pull request you open has panels of its own beside the list: its page on
GitHub, its Claude review once one has started, and its details. They are tabs, all
in one place to begin with, drawn by the Advanced Docking System (ADS, through
PySide6-QtAds): a tab can be dragged out of its row and dropped beside, above or below
another panel, or onto another place as one of its tabs, and the dividers between the
places set their sizes. No panel can be pulled out of the window. A menu above them
turns each on or off, as does the close button on its tab. Each pull request keeps its own layout:
the panels it was last shown with, arranged as it was left. Each panel's page is a
pane that is kept, so going back to a pull request shows it exactly as you left it:
where you were on GitHub, how far you had scrolled, a comment half written. The
list is the way to switch between pull requests, and the tabs and the menu between one pull
request's views. A button puts the list itself away, to give the panels its room. Beside
it, the strip says where the pull request on show stands, as its row in the list does.

A Claude panel shows a page of this app that draws a Claude session's terminal (see
terminal.py), or, while the review's first pass is still running, what that pass
is doing. The session itself runs on the app's server, so the pane can come and
go without disturbing it. Before a pull request has a review, its Claude panel offers
to start one, or to connect a Claude Code session you already have. A Details panel
shows this app's own page about the pull request.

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
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import PySide6QtAds as ads
from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QObject,
    QPointF,
    QRect,
    QSize,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QDesktopServices,
    QIcon,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineScript,
    QWebEngineSettings,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QToolBar,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from . import launcher

APP_NAME = "Review Docket"
LIST_SHARE = 0.42          # how much of the window the list takes until the divider is moved
KEEP_OPEN = 20             # how many pull requests keep their panes, unless the configuration says otherwise
KEPT_LAYOUTS = 400         # how many pull requests' layouts are remembered from one run to the next
# What a page "goes" to when it wants something of this window; see DocketWindow.answer.
SHELL = "/shell/"
ROW_PATH = "/shell/row"            # show a pull request beside the list, with one of its panels in front
TABS_PATH = "/shell/tabs"          # which review a pull request has, and so whether it has a Claude panel
CLOSE_PATH = "/shell/close"        # put away the pane of the page that asks: a terminal that has been ended
CHANGED_PATH = "/shell/changed"    # the page changed something that this app's other pages may be showing
BAR_PATH = "/shell/bar"            # the list's top bar is this tall, in these colours: the strip over the panels matches it
SESSION_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
ARRANGEMENT = re.compile(r"[A-Za-z0-9+/]{1,20000}={0,2}")      # ADS's record of the panels, as base64
OTHER = "(other)"          # the pane for anything that is not one pull request's own
START = "claude-start:"    # a pull request's Claude pane while it has no review: start one, or connect a session
STATUS_EVERY = 30_000      # how often, in milliseconds, the strip asks again where the pull request on show stands
STRIP_LEAST = 24           # the strip is never shorter than this, however far the list is zoomed out
# Put in the list's page by this window: it tells the window how tall the page's top bar is, in the page's own
# pixels, and the colours of the page, its words and the line under the bar, for the strip over the panels to
# match. It says so once the page has loaded, and again only when one of those changes: when the bar wraps onto
# another line as the list narrows, or the page goes from light to dark.
BAR_WATCH = """(() => {
  const bar = document.querySelector("header.bar");
  if (!bar) return;
  let told = "";
  const tell = () => {
    const page = getComputedStyle(document.body);
    const now = JSON.stringify({
      height: bar.getBoundingClientRect().height,
      background: page.backgroundColor,
      ink: page.color,
      rule: getComputedStyle(bar).borderBottomColor,
    });
    if (now === told) return;
    told = now;
    location.assign("/shell/bar?" + new URLSearchParams({ said: now }));
  };
  // Not before the page has loaded: a word to the window is a navigation, and would cut short what is still loading.
  const watch = () => {
    new ResizeObserver(tell).observe(bar);
    matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => requestAnimationFrame(tell));
  };
  if (document.readyState === "complete") watch();
  else addEventListener("load", watch, { once: true });
})();"""
CSS_RGB = re.compile(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*([\d.]+)\s*)?\)")
# A pull request's panels, in the order of their tabs to begin with, and what each is called. A pull
# request that has not been opened before shows the first alone. Every pull request can have all three:
# one with no Claude review to show has a Claude panel that offers to start one, or to connect a session.
PANELS = {"github": "GitHub", "claude": "Claude", "details": "Details"}
FIRST_PANEL = next(iter(PANELS))
# Two of the panels, as tabs, went by other names for their first day. What that day's window wrote down still counts.
ONCE_CALLED = {"history": "details", "review": "claude"}
# What a panel can do: be moved, and be closed (by its switch, its close button or the middle button
# on its tab) except when it is the last one on. Never float: no way out of the window is offered.
# Closing is the window's to do, so that it is the same however it is asked for.
MOVABLE = ads.CDockWidget.DockWidgetFeature.DockWidgetMovable
CLOSABLE = ads.CDockWidget.DockWidgetFeature.DockWidgetClosable | ads.CDockWidget.DockWidgetFeature.CustomCloseHandling
# Where this window's own additions to ADS's style sheet begin, so that they can be put back after ADS
# loads its own again, as it does when the desktop goes from light to dark.
OWN_STYLE = "\n/* Review Docket */\n"
# Each panel holds its own kind of page, and each kind has a zoom of its own and a colour while it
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
SIDES = {"list": "The list", **PANELS}
# The sizes a browser steps through when you zoom, as fractions of the page's own size.
ZOOM_STEPS = (0.25, 0.33, 0.5, 0.67, 0.75, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0, 5.0)

# Tells a page of this app that it is inside this window, so that it asks for panels here and not for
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
  <p>Choose a pull request's title in the list, or press <strong>Enter</strong> on its row, and it opens
     here with panels of its own: <strong>GitHub</strong>, <strong>Claude</strong> to start a Claude
     review or carry on a session of yours, and <strong>Details</strong>. The Panels menu above turns each on
     or off, as tabs of one place.</p>
  <p>Drag a panel by its tab to put it beside, above or below another, or among another place's tabs.
     Each pull request comes back with the panels you left it with, arranged as you left them, and
     each panel is kept as you left it.</p>
  <p>The GitHub panels keep their own sign-in. If GitHub asks, <a href="https://github.com/login">sign in to
     GitHub</a> here once; it is remembered on this machine.</p>
  <p class="fine">Drag a divider to give a side more room. The button at the far left, or <strong>F9</strong>, hides the list and brings it back.</p>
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


def bar_watch() -> QWebEngineScript:
    """The script that has the list's page say how tall its top bar is, and its colours. See BAR_WATCH."""
    watch = QWebEngineScript()
    watch.setName("review-docket-bar")
    watch.setSourceCode(BAR_WATCH)
    watch.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
    watch.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    return watch


class ListPage(QWebEnginePage):
    """The list. It stays on this app; everything else it is asked to show goes beside it."""

    def __init__(self, profile: QWebEngineProfile, window: DocketWindow, parent=None) -> None:
        super().__init__(profile, parent)
        self._window = window

    def createWindow(self, _kind):  # noqa: N802 (Qt's naming)
        # The page asked for a new window or tab without saying which pull request it is for.
        return self._window.open_other().page()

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
    """A pull request's GitHub pane. Links that ask for a new browser tab stay in it."""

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
        return self._window.open_other().page()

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


class Elided(QLabel):
    """A line of words that fits the room it is given: cut short with an ellipsis, not pushing what is beside it away.

    It asks for room for the whole of it, and makes do with less, down to none. The whole of it
    is there for the pointer while it is cut short.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._whole = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)

    def setText(self, text: str) -> None:  # noqa: N802 (Qt's naming)
        self._whole = text
        self.updateGeometry()               # it asks for room for the whole of it
        self._fit()

    def text(self) -> str:
        return self._whole

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.fontMetrics().horizontalAdvance(self._whole) + 4, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        shown = self.fontMetrics().elidedText(self._whole, Qt.TextElideMode.ElideRight, max(self.width(), 0))
        if super().text() != shown:
            super().setText(shown)          # which can lay the strip out again, and fit this anew, before it returns
        self.setToolTip(self._whole if super().text() != self._whole else "")


class KeepInside(QObject):
    """Keeps a panel being dragged inside the window on Wayland, where ADS would let it out.

    A panel that cannot float stays in the window on X11: let go of it outside, and nothing
    happens. On Wayland, ADS 5.1 turns a drag that leaves the window into a window of the
    panel's own, floatable or not. There, the moves of the pointer past the window's edge are
    not passed on to what is being dragged: the drag stops at the edge, with its preview where
    it last was, and letting go puts the panel where the preview shows, or nowhere.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.active = QApplication.platformName().startswith("wayland")

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt's naming)
        if not self.active or event.type() != QEvent.Type.MouseMove or not event.buttons() & Qt.MouseButton.LeftButton:
            return False
        window = watched.window()
        return not window.rect().contains(window.mapFromGlobal(event.globalPosition().toPoint()))


@dataclass(frozen=True)
class Layout:
    """How one pull request is laid out beside the list: the panels that are on, and how they were arranged.

    The arrangement is ADS's own record of the panels (which place each is in, which tab is in
    front in each place, and their sizes), as base64. The panels say which are on; what the
    arrangement says about that is overruled.
    """

    panels: tuple[str, ...] = (FIRST_PANEL,)
    arrangement: str = ""

    def turned(self, panel: str, on: bool) -> Layout:
        """This layout with one panel turned on or off. The panels keep their own order, whatever the order of asking."""
        wanted = set(self.panels) | {panel} if on else set(self.panels) - {panel}
        return replace(self, panels=tuple(name for name in PANELS if name in wanted))


def _kept_layouts(kept: dict) -> dict[str, Layout]:
    """The layouts written down by an earlier run, least recently shown first. Anything damaged is left out.

    A window from before the panels wrote down only the tab each pull request was left on,
    under "tabs". That tab becomes the one panel it starts with. Panels from before ADS were
    written down with their widths, and then with Qt's own docks' arrangement, which ADS cannot
    read: neither means anything now, but their panels still count. ADS's arrangement is kept
    under a name of its own, "docking", so that neither kind is ever taken for the other.
    """
    found: dict[str, Layout] = {}
    tabs = kept.get("tabs")
    for row, tab in (tabs.items() if isinstance(tabs, dict) else ()):
        tab = ONCE_CALLED.get(tab, tab) if isinstance(tab, str) else None
        if tab in PANELS:
            found[row] = Layout((tab,))
    layouts = kept.get("layouts")
    for row, layout in (layouts.items() if isinstance(layouts, dict) else ()):
        if not isinstance(layout, dict) or not isinstance(layout.get("panels"), list):
            continue
        panels = tuple(name for name in PANELS if name in layout["panels"])
        arrangement = layout.get("docking")
        arrangement = arrangement if isinstance(arrangement, str) and ARRANGEMENT.fullmatch(arrangement) else ""
        if panels:
            found.pop(row, None)
            found[row] = Layout(panels, arrangement)
    return {row: layout for row, layout in found.items() if layout != Layout()}


class DocketWindow(QMainWindow):
    def __init__(self, base: str, data_dir: Path, keep_open: int = KEEP_OPEN, terminal_theme: str = "dark") -> None:
        super().__init__()
        self.base = base
        self.keep_open = max(keep_open, 1)
        self.terminal_theme = terminal_theme if terminal_theme in TERMINAL_BLANK else "dark"
        self._state_path = data_dir / "desktop" / "window.json"
        self.remember = True               # turned off for a self-check, which sets a layout of its own
        self._kept = self._read_state()
        # How far each kind of view is zoomed. The GitHub panes share one size, the terminals another,
        # and the details a third: a size suits your eyes, not one page.
        kept_zoom = self._kept.get("zoom")
        kept_zoom = {ONCE_CALLED.get(side, side): zoom for side, zoom in kept_zoom.items()} if isinstance(kept_zoom, dict) else {}
        self.zoom = {side: _a_zoom(kept_zoom.get(side)) for side in SIDES}
        if "details" not in kept_zoom:
            self.zoom["details"] = self.zoom["list"]       # both are this app's own pages: they start alike
        # The panels each pull request was last shown with, least recently shown first. One shown on
        # GitHub alone needs no remembering.
        self.layouts: dict[str, Layout] = _kept_layouts(self._kept)
        # The session each pull request's Claude panel shows. One with no review has no such panel.
        self.review: dict[str, str] = {}
        self._zooming = False              # set while this window changes a zoom itself
        self._arranging = False            # set while this window moves the panels itself
        self._arranged_for: str | None = None           # the pull request whose arrangement the panels have
        self._keyboard_follows = False     # set while a tab you chose takes the keyboard from the one it covers
        # The list's top bar, as its page last said it is: its height in the page's own pixels, and its colours.
        # The strip over the panels matches it, at the list's zoom. None until the page has said.
        self._list_bar: dict | None = None
        self._list_sizes: list[int] | None = None       # the divider's place before the list was put away
        self.setWindowTitle(APP_NAME)

        # One browser profile for every view, kept with the rest of this machine's data.
        self.profile = QWebEngineProfile("review-docket", self)
        self.profile.setPersistentStoragePath(str(data_dir / "desktop" / "profile"))
        self.profile.setCachePath(str(data_dir / "desktop" / "cache"))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)

        # The panes, least recently shown first: one for each panel that has been opened, and one for
        # odds and ends. Each panel has a stack of its own, holding that kind of pane for every pull
        # request. `self.row` is the pull request on show, and `self.current` the pane in front: the
        # one last asked for.
        self.panes: dict[str, QWebEngineView] = {}
        self.current: str | None = None
        self.row: str | None = None
        self.stacks = {panel: QStackedWidget() for panel in PANELS}
        self.welcome = QWebEngineView()
        self.welcome.setPage(GitHubPage(self.profile, self.welcome))
        self._tint(self.welcome, "github")
        self.welcome.setHtml(WELCOME, QUrl("about:blank"))
        self._keep_zoom(self.welcome, "github")
        self.stacks["github"].addWidget(self.welcome)

        self.list = QWebEngineView()
        list_page = ListPage(self.profile, self, self.list)
        list_page.scripts().insert(in_desktop_flag())
        list_page.scripts().insert(bar_watch())
        self.list.setPage(list_page)
        self._tint(self.list, "list")
        self.list.loadFinished.connect(lambda _ok: self._tell_list())
        self._keep_zoom(self.list, "list")

        # An arrangement is written down a moment after a panel stops moving, not at every step of a divider.
        self._save_soon = QTimer(self)
        self._save_soon.setSingleShot(True)
        self._save_soon.setInterval(500)
        self._save_soon.timeout.connect(lambda: self._save_state(layout=False))
        # Where the pull request on show stands, as the server says it, for the strip over the panels. It is
        # asked when another pull request comes, when a page changes something, and every so often besides.
        self.status: dict | None = None
        self.network = QNetworkAccessManager(self)
        self._status_asked = 0
        self._status_soon = QTimer(self)
        self._status_soon.setInterval(STATUS_EVERY)
        self._status_soon.timeout.connect(self._ask_status)
        self._status_soon.start()
        # No panel can be dragged out of the window, but should one get out anyway, this puts it back.
        self.keep_inside = KeepInside(self)
        self._taking_back = QTimer(self)
        self._taking_back.setInterval(150)
        self._taking_back.timeout.connect(self._take_back)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.list)
        self.splitter.addWidget(self._beside())
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.setCentralWidget(self.splitter)

        for keys, steps in (("Ctrl++", 1), ("Ctrl+=", 1), ("Ctrl+-", -1), ("Ctrl+0", 0)):
            QShortcut(QKeySequence(keys), self, lambda steps=steps: self.step_zoom(steps))
        # Follow the desktop if it goes from light to dark, or back, while the window is open.
        QApplication.styleHints().colorSchemeChanged.connect(lambda _scheme: self._tint_all())
        # The strip's keys belong to wherever you are typing; see _scope_keys.
        QApplication.instance().focusChanged.connect(self._focus_moved)

        self._restore()
        self._arrange()
        self._refresh_toggles()
        self._refresh_bar()
        self.list.setUrl(QUrl(base))
        # The keyboard starts with the list, where its keys are. Left to itself, Qt gives it to the
        # first thing that can take it, which is the address in the strip.
        self.list.setFocus()

    # ------------------------------------------------------------- panes

    def view(self) -> QWebEngineView:
        """The pane in front: the one last asked for, or the welcome page before any is opened."""
        return self.panes[self.current] if self.current in self.panes else self.welcome

    def github_view(self) -> QWebEngineView | None:
        """What the GitHub panel holds: a pull request's page, the pane for odds and ends, or the welcome page.

        None while the GitHub panel is turned off: its stack still holds a pane, but one you cannot see.
        """
        return self.stacks["github"].currentWidget() if FIRST_PANEL in self.shown() else None

    def side(self) -> str:
        """The kind of page in front: 'github', 'claude' for a terminal, or 'details'."""
        return self.view().property("side") or "github"

    def tab(self) -> str | None:
        """The panel in front, of the pull request on show. None when nothing of a pull request's is."""
        return self.view().property("tab") if self.current in self.panes else None

    def panels_of(self, row: str | None) -> list[str]:
        """The panels a pull request can have: all of them. With no pull request on show, none."""
        return [] if row is None else list(PANELS)

    def layout_of(self, row: str) -> Layout:
        return self.layouts.get(row, Layout())

    def shown(self) -> list[str]:
        """The panels on show: those of the pull request on show that it can have, or GitHub's alone.

        A pull request whose layout has nothing it can show, such as one left on a review it
        no longer has, shows GitHub. So does a page that is no pull request's.
        """
        if self.row is None:
            return [FIRST_PANEL]
        return self._shown(self.row)

    def _shown(self, row: str) -> list[str]:
        can = self.panels_of(row)
        return [panel for panel in self.layout_of(row).panels if panel in can] or [FIRST_PANEL]

    def _pane_of(self, row: str, panel: str) -> tuple[str, str]:
        """The key of a pull request's pane for a panel, and the address of this app's page it starts at."""
        place = quote(row, safe="")
        if panel == "claude" and row in self.review:
            return f"claude:{self.review[row]}", f"{self.base}/session/{self.review[row]}/terminal"
        if panel == "claude":
            # No review to show: this app's page that offers to start one, or to connect a session of yours.
            return f"{START}{row}", f"{self.base}/pr/{place}/claude"
        if panel == "details":
            return f"details:{row}", f"{self.base}/pr/{place}"
        # The app's own way to the pull request: it sends the pane on to GitHub.
        return f"github:{row}", f"{self.base}/pr/{place}/github"

    def show_row(self, row: str, panel: str | None = None, *, address: str | None = None, exact: bool = False) -> None:
        """Show a pull request beside the list, with the panels it was last shown with.

        Naming a `panel` turns that one on too, if it was off, and puts it in front. A pane
        that is already open is shown as it was left; that is the point of keeping it.
        `exact` with an `address` is for a link to one particular comment on GitHub,
        which is gone to even so.
        """
        asked = panel in self.panels_of(row)             # a review it does not have is not asked for
        if asked and panel not in self.layout_of(row).panels:
            self._set_layout(row, self.layout_of(row).turned(panel, True))
        shown = self._shown(row)
        before = list(self.panes)                         # least recently shown first
        keys = {}
        for each in shown:
            key, home = self._pane_of(row, each)
            fresh = key not in self.panes
            # A Claude panel with no review holds one of this app's own pages, not a terminal: it looks and zooms like the details.
            side = "details" if key.startswith(START) else each
            view = self.pane(key, side, row=row, tab=each, home=home)
            if each == "github" and panel == "github" and exact and address:
                if view.url().toString() != address:
                    view.setUrl(QUrl(address))
            elif fresh:
                view.setUrl(QUrl(home))
            keys[each] = key
        if asked:
            front = panel
        elif self.row == row and self.tab() in shown:
            front = self.tab()                           # turning panels on and off leaves the front where it was
        else:
            # Back to a pull request: the panel you were last in is in front again.
            used = [each for each in shown if keys[each] in before]
            front = max(used, key=lambda each: before.index(keys[each])) if used else shown[0]
        # The page that offered to start a review or connect a session has done its work once there is one.
        stale = self.panes.pop(f"{START}{row}", None) if row in self.review else None
        typing_there = stale is not None and self._has_keyboard(stale)
        self._bring(row, [keys[each] for each in shown if each != front] + [keys[front]])
        if stale is not None:
            self._discard(stale, typing_there)
        if asked and panel == "claude":
            self.view().setFocus()   # a terminal is for typing in: asked for by name, the keys go to it at once

    def show_other(self, address: str) -> None:
        """Show a page that is no pull request's own: a link followed out of the list or a terminal."""
        view = self.open_other()
        if view.url().toString() != address:
            view.setUrl(QUrl(address))

    def open_other(self) -> QWebEngineView:
        """Bring the pane for odds and ends forward, made if need be, in the GitHub panel."""
        view = self.pane(OTHER)
        self._bring(None, [OTHER])
        return view

    def pane(
        self, key: str, side: str = "github", *, row: str | None = None, tab: str | None = None, home: str | None = None
    ) -> QWebEngineView:
        """The pane kept under `key`, made if need be.

        `side` says what kind of page a new pane holds, and so which panel it goes in; `row`
        and `tab` whose panel it is, if it is one; `home` the address of this app's page it
        is made for.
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
            view.setProperty("panel", tab or side)     # the panel whose stack it is in
            view.urlChanged.connect(lambda _url, view=view: self._refresh_bar() if view is self.github_view() else None)
            view.loadFinished.connect(lambda _ok, view=view: self._refresh_bar() if view is self.github_view() else None)
            view.loadStarted.connect(lambda view=view: self._loading(view, 1))
            view.loadProgress.connect(lambda percent, view=view: self._loading(view, percent))
            view.loadFinished.connect(lambda _ok, view=view: self._loading(view, 100))
            self.stacks[tab or side].addWidget(view)
            self.panes[key] = view
        return view

    def _bring(self, row: str | None, keys: list[str]) -> None:
        """Put panes on show, the last of `keys` in front, and have everything around them say so."""
        if row != self._arranged_for:
            self._capture()                                # how the one going away was arranged
        if row != self.row:
            self._show_status(None)                        # what the strip said was the one going away's
            QTimer.singleShot(0, self._ask_status)         # once it is on show
        for key in keys:
            self.panes[key] = self.panes.pop(key)          # most recently shown goes last
        self.current = keys[-1]
        self.row = row
        if row is not None and row in self.layouts:
            self.layouts[row] = self.layouts.pop(row)      # and so does its layout
        self._arrange()
        self._trim()
        self._refresh_toggles()
        self._refresh_bar()
        self._tell_list()

    def _arrange(self) -> None:
        """Show the panels of what is on show, each with its pane, arranged as they were left.

        Coming to a pull request puts its panels back where they were. Turning a panel on or
        off in it moves nothing else: ADS shows a panel where it last was. The panel in front
        is brought to the front of its place.
        """
        shown = self.shown()
        front = self.tab() or FIRST_PANEL
        for panel in shown:
            if self.row is not None:
                view = self.panes.get(self._pane_of(self.row, panel)[0])
            else:
                view = self.panes.get(OTHER) if self.current == OTHER else self.welcome
            if view is not None:
                self.stacks[panel].setCurrentWidget(view)
        moving = self.row != self._arranged_for or self.row is None
        # Hiding what holds the keyboard has Qt pass it on as the Tab key would, and a page handed it
        # that way puts it in its first box. ADS hides a panel that goes behind another as a tab, or is
        # turned off, and all of them while it puts an arrangement back. Anything of the panels' that
        # has the keyboard and may be hidden lets go of it first, and the pane in front takes it after.
        focused = QApplication.focusWidget()
        handing = (
            focused is not None
            and any(dock.isAncestorOf(focused) for dock in self.docks.values())
            and (moving or not self.view().isAncestorOf(focused))
        )
        if handing:
            focused.clearFocus()
        self._arranging = True
        self.dock_manager.setUpdatesEnabled(False)          # one change to see, not each step of it
        try:
            if moving:
                kept = self.layout_of(self.row).arrangement if self.row is not None else ""
                if not (kept and self.dock_manager.restoreState(QByteArray.fromBase64(kept.encode()))):
                    self.dock_manager.restoreState(self._first_arrangement)
                self._arranged_for = self.row
            came = [panel for panel in shown if self.docks[panel].isClosed()]
            for panel, dock in self.docks.items():
                if dock.isClosed() == (panel in shown):
                    dock.toggleView(panel in shown)
            self.docks[front].setAsCurrentTab()
            self._make_room(came)
        finally:
            self.dock_manager.setUpdatesEnabled(True)
            self._arranging = False
        if handing:
            self.view().setFocus()

    def _make_room(self, panels: list[str]) -> None:
        """Give each panel just turned on a fair share of the room, if it came back to next to none.

        A panel comes back where it last was. If that was a place of its own, ADS gives the place
        the size it last had, which for one put back by an arrangement can be a sliver. A place
        that needs room takes it from the others beside it, which keep their sizes relative to
        each other; so does each place that holds it, out to the edge of the panels.
        """
        for panel in panels:
            widget = self.docks[panel].dockAreaWidget()
            while widget is not None and widget is not self.dock_manager:
                splitter = widget.parentWidget()
                if not isinstance(splitter, QSplitter):
                    break
                splitter.refresh()                           # sizes as they are now, with what has just been shown
                sizes = splitter.sizes()
                showing = [index for index in range(splitter.count()) if not splitter.widget(index).isHidden()]
                here = splitter.indexOf(widget)
                total = sum(sizes[index] for index in showing)
                fair = total // max(len(showing), 1)
                if len(showing) > 1 and sizes[here] < fair // 2:
                    rest = total - sizes[here]
                    for index in showing:
                        sizes[index] = fair if index == here else sizes[index] * (total - fair) // max(rest, 1)
                    splitter.setSizes(sizes)
                widget = splitter

    def _capture(self) -> None:
        """Note how the panels of the pull request on show are arranged, for when it is next shown.

        One panel alone is not arranged at all, so there is nothing to note. What was noted while
        it had more is kept, for when they come back.
        """
        row = self._arranged_for
        if row is None or self._arranging or len(self._shown(row)) < 2:
            return
        arrangement = bytes(self.dock_manager.saveState().toBase64()).decode()
        if arrangement != self.layout_of(row).arrangement:
            self._set_layout(row, replace(self.layout_of(row), arrangement=arrangement), soon=True)

    def _dock_moved(self, *_) -> None:
        """A panel was dropped somewhere new, or a divider moved: that is how this pull request is now arranged."""
        self._watch_splitters()
        if not self._arranging:
            self._capture()

    def _dock_turned(self, panel: str) -> None:
        """A panel was opened or closed by something other than this window, which ADS might do.

        Its switch follows, and the pull request is left with it so. The window's own ways of
        turning a panel on or off, the close button on its tab among them, say so first.
        """
        if self._arranging or self.row is None:
            return
        on = not self.docks[panel].isClosed()
        if on == (panel in self.shown()):
            return
        self._arranging = True               # what follows moves panels too, and must not be taken for you
        try:
            self._set_layout(self.row, self.layout_of(self.row).turned(panel, on))
        finally:
            self._arranging = False
        self.show_row(self.row)
        self._capture()

    def _tab_choosing(self, area) -> None:
        """A tab is about to come to the front of its place. The keyboard lets go of the one it covers, if it has it."""
        if self._arranging:
            return
        going = area.currentDockWidget()
        focused = QApplication.focusWidget()
        if going is not None and focused is not None and going.isAncestorOf(focused):
            self._keyboard_follows = True
            focused.clearFocus()             # see _arrange: hidden while it held the keyboard, a page would pass it on

    def _tab_chosen(self, area) -> None:
        """A tab came to the front of its place: its pane is the one in front now, and the keyboard goes with it."""
        follows, self._keyboard_follows = self._keyboard_follows, False
        if self._arranging:
            return
        dock = area.currentDockWidget()
        panel = dock.property("panel") if dock is not None else None
        if self.row is not None and panel in self.shown():
            key = self._pane_of(self.row, panel)[0]
            if key in self.panes and key != self.current:
                self.panes[key] = self.panes.pop(key)          # most recently shown goes last
                self.current = key
                self._refresh_bar()
                self._tell_list()
            self._capture()
        if follows:
            self.view().setFocus()

    def _watch_area(self, area) -> None:
        """Follow a place the panels can be in: which of its tabs is in front, and drags of the whole place by its strip."""
        area.currentChanging.connect(lambda _index, area=area: self._tab_choosing(area))
        area.currentChanged.connect(lambda _index, area=area: self._tab_chosen(area))
        strip = area.titleBar()
        strip.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)   # its menu is for floating and closing places
        for widget in (strip, *strip.findChildren(QWidget)):
            widget.installEventFilter(self.keep_inside)

    def _watch_splitters(self) -> None:
        """Notice the dividers between places being moved, including those of places made since last time."""
        for splitter in self.dock_manager.findChildren(ads.CDockSplitter):
            if not splitter.property("watched"):
                splitter.setProperty("watched", True)
                splitter.splitterMoved.connect(self._dock_moved)

    def _floated(self, _container) -> None:
        """A panel got out of the window, which nothing on offer should allow. It goes back in once it is let go."""
        self._taking_back.start()

    def _take_back(self) -> None:
        """Put every panel that is out of the window back in it, as a tab of the first place there.

        Not while a mouse button is down: it may still be being dragged, and pulling it in mid-drag
        would break the drag. The timer tries again a moment later.
        """
        floating = self.dock_manager.floatingWidgets()
        if floating and QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return
        self._taking_back.stop()
        home = next(iter(self.dock_manager.openedDockAreas()), None)
        self._arranging = True
        try:
            for container in floating:
                for dock in container.dockWidgets():
                    if home is None:
                        home = self.dock_manager.addDockWidget(ads.DockWidgetArea.CenterDockWidgetArea, dock)
                    else:
                        self.dock_manager.addDockWidgetTabToArea(dock, home)
        finally:
            self._arranging = False
        self._capture()

    def _set_layout(self, row: str, layout: Layout, *, soon: bool = False) -> None:
        """Note a pull request's layout, so that it comes back so: later in this run, or in the next."""
        was = self.layouts.pop(row, Layout())
        if layout != Layout():
            self.layouts[row] = layout                      # most recently shown goes last
        for longest_unseen in list(self.layouts)[: max(len(self.layouts) - KEPT_LAYOUTS, 0)]:
            del self.layouts[longest_unseen]
        if was != layout:
            if soon:
                self._save_soon.start()
            else:
                self._save_state(layout=False)

    def toggle(self, panel: str, on: bool) -> None:
        """Turn one of the pull request's panels on or off, as its button does.

        The last panel on show stays on: there would be nothing beside the list. A panel
        turned off keeps its pane, as it was left, for when it is turned on again.
        """
        if self.row is None or panel not in self.panels_of(self.row):
            self._refresh_toggles()
            return
        if on:
            self.show_row(self.row, panel)
            self.view().setFocus()                          # the keys follow you over, as to a tab
            self._capture()
            return
        shown = self.shown()
        if shown == [panel]:
            self._refresh_toggles()
            return
        self._set_layout(self.row, self.layout_of(self.row).turned(panel, False))
        self.show_row(self.row)
        self._capture()

    def toggle_list(self, on: bool) -> None:
        """Put the list away, to give the panels its room, or bring it back."""
        if self.list.isHidden() != on:
            return                              # already so
        if not on:
            self._list_sizes = self.splitter.sizes()
            if self._has_keyboard(self.list):
                self.view().setFocus()
        self.list.setHidden(not on)
        if on and self._list_sizes:
            self.splitter.setSizes(self._list_sizes)
        self.list_toggle.setChecked(on)
        self._describe_list_toggle()
        self._save_state(layout=False)

    def _describe_list_toggle(self) -> None:
        """Have the list's button say what it will do: hide the list, or show it."""
        tip = "Hide the list (F9)" if not self.list.isHidden() else "Show the list (F9)"
        self.list_toggle.setToolTip(tip)
        self.list_toggle.setStatusTip(tip)

    def learn(self, row: str, session: str) -> None:
        """Take a page's word for which review a pull request has, or that it has none.

        Its Claude panel comes and goes with this. A review whose terminal is open here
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
            self.show_row(row)

    def answer(self, address: str, asker: str | None = None) -> None:
        """Do what a page asked for by "going" to an address under /shell/.

        `asker` is the pane the page is in. The list is in none.
        """
        url = urlparse(address)
        asked = {name: values[-1] for name, values in parse_qs(url.query, keep_blank_values=True).items()}
        row = asked.get("id", "")[:300]
        if url.path == BAR_PATH:
            if asker is None:
                self._list_bar_said(asked.get("said"))      # only the list's own bar counts
        elif url.path == CHANGED_PATH:
            self._pass_on(asker)
        elif url.path == CLOSE_PATH:
            if asker is not None:
                self.close_pane(asker)
        elif not row:
            return
        elif url.path == TABS_PATH:
            self.learn(row, asked.get("session", ""))
        elif url.path == ROW_PATH:
            panel = asked.get("tab") or None
            session = asked.get("session")
            news = False
            if panel == "claude" and session and SESSION_ID.fullmatch(session):
                news = self.review.get(row) != session
                self.review[row] = session        # a review asked for by name is the one to show
            elif session is not None:
                self.learn(row, session)
            github = asked.get("github", "")
            self.show_row(
                row, panel, address=github if may_show(github, self.base) else None, exact=asked.get("exact") == "1"
            )
            if news and asker is not None:
                self._pass_on(asker)              # a review started, or a session connected, from a pane: the list should know

    def close_pane(self, key: str) -> None:
        """Close one pane and forget what was open in it: a terminal whose session has been ended.

        Its panel is turned off with it, so that going back to the pull request does not start
        the terminal again. A pull request left with no panel at all shows GitHub if that is
        open, and its details if not.
        """
        view = self.panes.pop(key, None)
        if view is None:
            return
        row, panel = view.property("row"), view.property("tab")
        typing_there = self._has_keyboard(view)
        shown_here = row is not None and panel in self.panels_of(row) and self._pane_of(row, panel)[0] == key
        if shown_here:
            left = self.layout_of(row).turned(panel, False)
            if not left.panels:
                left = replace(left, panels=(FIRST_PANEL if f"{FIRST_PANEL}:{row}" in self.panes else "details",))
            self._set_layout(row, left)
        if row is not None and row == self.row:
            self.show_row(row)
        elif row is None and key == self.current:
            self._show_last()
        self._discard(view, typing_there)

    def close_row(self) -> None:
        """Close every pane of the pull request on show, and go back to what was shown before it.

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

    def _has_keyboard(self, view: QWidget) -> bool:
        """Say whether a widget, or something inside it such as a page, is where typing goes at the moment."""
        focused = QApplication.focusWidget()
        return focused is not None and (focused is view or view.isAncestorOf(focused))

    def _discard(self, view: QWebEngineView, typing_there: bool = False) -> None:
        """Take a pane that is no longer kept out of the window and destroy it.

        `typing_there` says the keyboard was in it. Left to itself, Qt passes the keyboard on
        from a view that goes away as the Tab key would, and a page handed it that way puts
        it in its first box: the list's search, as like as not. It goes to what is now in front.
        """
        if typing_there:
            self.view().setFocus()
        self.stacks[view.property("panel")].removeWidget(view)
        _discard(view)

    def _show_last(self) -> None:
        """Show what was shown most recently, or the welcome page when nothing is left."""
        key = next(reversed(self.panes), None)
        if key is None:
            self.current = self.row = None
            self._show_status(None)
            self._arrange()
            self._refresh_toggles()
            self._refresh_bar()
            self._tell_list()
        elif self.panes[key].property("row") is None:
            self._bring(None, [key])
        else:
            self.show_row(self.panes[key].property("row"))

    def _trim(self) -> None:
        """Close the panes of the pull requests not shown for longest, once more have panes than we keep."""
        recent: dict[str, None] = {}
        for key, view in self.panes.items():           # least recently shown first
            whose = view.property("row") or key
            recent.pop(whose, None)
            recent[whose] = None                       # a pull request is as recent as the latest of its panes
        mine = self.row or self.current
        spare = [whose for whose in recent if whose != mine][: max(len(recent) - self.keep_open, 0)]
        for key in [key for key, view in self.panes.items() if (view.property("row") or key) in spare]:
            self._discard(self.panes.pop(key))

    def _tell_list(self) -> None:
        """Let the list mark the pull request on show and its panels, and those with panes kept open behind it."""
        state = {
            "row": self.row,
            "tab": self.tab(),
            "panels": self.shown() if self.row is not None else [],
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
            if key != asker and view.property("side") == "details":       # the details, and Claude panels with no review
                view.page().runJavaScript(script)
        self._ask_status()                        # a lane moved, or a review started: the strip says so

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
        self._style_strip()                         # the list's page says its own new colours when it changes
        # ADS loads its style sheet anew when the desktop goes from light to dark, and perhaps only once
        # this has run: lay this window's additions over it after that.
        QTimer.singleShot(0, self._style_docks)

    def _style_strip(self) -> None:
        """The strip is the colour of the list's page, with its words' colour and the line under it that its
        top bar has, so the two read as one band across the window, whatever the desktop's own colours. Its
        buttons are pictures in rounded squares, the list's filled in while the list is on show. The times
        are a step quieter than the words before them, as on the row."""
        bar = self._list_bar
        around = bar["background"] if bar else QApplication.palette().color(QPalette.ColorRole.Window)
        words = bar["ink"] if bar and bar["ink"] else QApplication.palette().color(QPalette.ColorRole.WindowText)
        dark = around.lightness() < 128
        self.strip.setStyleSheet(
            f"#strip {{ background: {bar['background'].name()}; border-bottom: 1px solid {bar['rule'].name()}; }}" if bar else ""
        )
        on, over = (around.lighter(170), around.lighter(135)) if dark else (around.darker(115), around.darker(106))
        self.list_toggle.setStyleSheet(
            "QToolButton { padding: 4px 6px; margin: 3px 2px; border: 0; border-radius: 4px; background: transparent; }"
            f"QToolButton:checked {{ background: {on.name()}; }}"
            f"QToolButton:hover:!checked {{ background: {over.name()}; }}"
        )
        self.list_toggle.setIcon(_sidebar(words))
        # The Panels button is the same rounded square, with room for the small arrow that says it opens a menu.
        self.panels_button.setStyleSheet(
            "QToolButton { padding: 4px 14px 4px 6px; margin: 3px 2px; border: 0; border-radius: 4px; background: transparent; }"
            f"QToolButton:hover, QToolButton:pressed {{ background: {over.name()}; }}"
            "QToolButton::menu-indicator { subcontrol-origin: padding; subcontrol-position: right center; right: 3px; }"
        )
        self.panels_button.setIcon(_panes(words))
        self.reason.setStyleSheet(f"color: {words.name()};")
        self.times.setStyleSheet(f"color: rgba({words.red()}, {words.green()}, {words.blue()}, 0.7);")

    def _list_bar_said(self, said) -> None:
        """Take the list's page's word for its top bar: its height in its own pixels, and its colours.

        The page says so when it is shown, and again whenever its bar changes: when it wraps onto
        another line as the list narrows, and when the page goes from light to dark. Anything it
        could not say leaves the strip as it was.
        """
        try:
            bar = json.loads(said) if isinstance(said, str) and said else None
        except ValueError:
            return
        if not isinstance(bar, dict):
            return
        height, background, rule = bar.get("height"), _css_colour(bar.get("background")), _css_colour(bar.get("rule"))
        if isinstance(height, bool) or not isinstance(height, (int, float)) or not 0 < height < 1000 or background is None:
            return
        self._list_bar = {"height": height, "background": background, "rule": rule or background, "ink": _css_colour(bar.get("ink"))}
        self._fit_strip()

    def _fit_strip(self) -> None:
        """Make the strip as tall on the screen as the list's top bar is, and its colours the list's.

        The page measures its bar in its own pixels, which the list's zoom makes bigger or smaller on
        the screen. The strip's buttons are sized to the height it is given, so they fit it however small.
        """
        if self._list_bar is None:
            return
        height = max(round(self._list_bar["height"] * self.zoom["list"]), STRIP_LEAST)
        self.strip.setFixedHeight(height)
        picture = max(12, min(round(height * 0.36), 26))
        for button in (self.list_toggle, self.panels_button):
            button.setIconSize(QSize(picture, picture))
        self._style_strip()

    def _ask_status(self) -> None:
        """Ask the server where the pull request on show stands. The answer comes to _status_came."""
        self._status_asked += 1
        if self.row is None:
            self._show_status(None)
            return
        request = QNetworkRequest(QUrl(f"{self.base}/pr/{quote(self.row, safe='')}/status"))
        request.setTransferTimeout(10_000)
        reply = self.network.get(request)
        asked, row = self._status_asked, self.row
        reply.finished.connect(lambda: self._status_came(reply, asked, row))

    def _status_came(self, reply: QNetworkReply, asked: int, row: str) -> None:
        """Show what the server said, unless it was asked about something no longer on show, or asked again since.

        It also says which review the pull request has, which the window takes as it would the
        list's word: the Claude panel follows it even while the list is put away. A pull request
        no longer tracked says nothing; any other failure leaves what was said, to be asked again.
        """
        reply.deleteLater()
        if asked != self._status_asked or row != self.row:
            return
        if reply.error() != QNetworkReply.NetworkError.NoError:
            if reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) == 404:
                self._show_status(None)
            return
        try:
            status = json.loads(bytes(reply.readAll().data()).decode("utf-8"))
        except ValueError:
            return
        if not isinstance(status, dict):
            return
        self._show_status(status)
        if isinstance(status.get("review"), str):
            self.learn(row, status["review"])

    def _show_status(self, status: dict | None) -> None:
        """Say in the strip where the pull request on show stands, and for how long, in words. Nothing while unknown."""
        def said(name: str) -> str:
            value = (status or {}).get(name)
            return value if isinstance(value, str) else ""

        self.status = {name: said(name) for name in ("reason", "said")} if status else None
        self.reason.setText(said("reason"))
        self.times.setText(said("said"))

    def _loading(self, view: QWebEngineView, percent: int) -> None:
        """Note how far a pane has got with loading, and show it if that pane is the one in the GitHub panel."""
        view.setProperty("loading", percent)
        if view is self.github_view():
            self._show_progress()

    def _show_progress(self) -> None:
        view = self.github_view()
        percent = view.property("loading") if view not in (None, self.welcome) else None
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
        """What the zoom keys act on: the list or the panel you last clicked or typed in, else the pane in front."""
        focused = QApplication.focusWidget()
        if focused is not None:
            if focused is self.list or self.list.isAncestorOf(focused):
                return "list"
            for panel, slot in self.slots.items():
                if slot.isAncestorOf(focused):
                    return self.stacks[panel].currentWidget().property("side") or panel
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
        if side == "list":
            self._fit_strip()                       # the list's bar is bigger or smaller on the screen now: so is the strip

    # ------------------------------------------------ beside the list

    def _beside(self) -> QWidget:
        """Everything beside the list: a strip over the panels, which are ADS tabs.

        The strip has the list's button, then where the pull request on show stands and for how
        long, as its row in the list says them, and at the far end a menu that turns its panels on
        and off.
        """
        strip = self.strip = QWidget()
        strip.setObjectName("strip")
        strip.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(strip)
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(0)

        # The list's own button: a picture of a window with its side pane, the way a sidebar is shown and
        # hidden elsewhere on the desktop, with F9, GNOME's key for it. It is for the whole window, not one
        # pull request, and so it stands apart from the rest. The keyboard stays where it was when it is used.
        self.list_toggle = QToolButton()
        self.list_toggle.setCheckable(True)
        self.list_toggle.setChecked(True)
        self.list_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_toggle.setAutoRaise(True)
        self.list_toggle.setIconSize(QSize(18, 18))
        self.list_toggle.setAccessibleName("List")
        self.list_toggle.toggled.connect(self.toggle_list)
        row.addWidget(self.list_toggle)
        self.list_key = QShortcut(QKeySequence(Qt.Key.Key_F9), self, self.list_toggle.click)

        # The panels' switches, in a menu under a picture of panes, beside the list's button: each tab has its
        # own close button besides, so a row of switches is not needed.
        self.panels_menu = QMenu(self)
        self.toggles: dict[str, QAction] = {}
        for panel, name in PANELS.items():
            action = self.panels_menu.addAction(name)
            action.setCheckable(True)
            action.setToolTip(f"Show or hide {name} for this pull request")
            action.triggered.connect(lambda on, panel=panel: self.toggle(panel, on))
            self.toggles[panel] = action
        self.panels_button = QToolButton()
        self.panels_button.setMenu(self.panels_menu)
        self.panels_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.panels_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.panels_button.setAutoRaise(True)
        self.panels_button.setIconSize(QSize(18, 18))
        self.panels_button.setToolTip("Panels: turn this pull request's GitHub, Claude and Details on or off")
        self.panels_button.setAccessibleName("Panels")
        row.addWidget(self.panels_button)

        rule = QFrame()
        rule.setFrameShape(QFrame.Shape.VLine)
        rule.setFrameShadow(QFrame.Shadow.Sunken)
        row.addSpacing(6)
        row.addWidget(rule)
        row.addSpacing(10)

        # Where the pull request on show stands, in bold, then how long it has waited and since anyone acted, in
        # words: what its row in the list says, so the strip says it with the list put away. Squeezed, the first is
        # cut short before the second.
        self.reason = Elided()
        font = self.reason.font()
        font.setBold(True)
        self.reason.setFont(font)
        row.addWidget(self.reason, 1)
        row.addSpacing(16)
        self.times = Elided()
        self.times.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        row.addWidget(self.times)
        row.addSpacing(8)
        self._style_strip()

        # The panels are tabs of ADS's, in a dock manager of their own, so that arranging them cannot move
        # the list. Its settings are for the whole program, and must be set before it is made.
        flag = ads.CDockManager.eConfigFlag
        ads.CDockManager.setConfigFlags(
            flag.AlwaysShowTabs                    # a panel alone in its place still has a tab to drag it by
            | flag.AllTabsHaveCloseButton          # each one's switch, on its tab; none on the last one on
            | flag.MiddleMouseButtonClosesTab      # as in a browser
            | flag.EqualSplitOnInsertion           # a panel dropped beside another shares the room evenly with it
            | flag.OpaqueSplitterResize            # the pages follow a divider as it moves
            | flag.DragPreviewShowsContentPixmap   # what is being dragged looks like what it is
            | flag.XmlCompressionEnabled           # a pull request's arrangement is then a few hundred bytes
        )   # and nothing else: no buttons on a place for floating or closing it, nor any double click that floats
        side = QWidget()
        self.dock_manager = ads.CDockManager(side)
        self.dock_manager.dockAreaCreated.connect(self._watch_area)
        self.dock_manager.dockAreasAdded.connect(self._dock_moved)
        self.dock_manager.dockAreasRemoved.connect(self._dock_moved)
        self.dock_manager.floatingWidgetCreated.connect(self._floated)
        self.docks: dict[str, ads.CDockWidget] = {}
        first_place = None
        for panel, name in PANELS.items():
            dock = ads.CDockWidget(self.dock_manager, name)
            dock.setObjectName(f"panel-{panel}")                # how ADS's record of the arrangement knows it
            dock.setProperty("panel", panel)
            content = self._github_panel() if panel == "github" else self.stacks[panel]
            dock.setWidget(content, ads.CDockWidget.eInsertMode.ForceNoScrollArea)   # a page scrolls itself
            dock.setFeatures(MOVABLE | CLOSABLE)
            dock.closeRequested.connect(lambda panel=panel: self.toggle(panel, False))
            dock.viewToggled.connect(lambda _on, panel=panel: self._dock_turned(panel))
            tab = dock.tabWidget()
            tab.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)     # its menu is for floating and closing
            tab.installEventFilter(self.keep_inside)
            centre = ads.DockWidgetArea.CenterDockWidgetArea
            if first_place is None:
                first_place = self.dock_manager.addDockWidget(centre, dock)
            else:
                self.dock_manager.addDockWidget(centre, dock, first_place)
            self.docks[panel] = dock
        self.docks[FIRST_PANEL].setAsCurrentTab()
        self._first_arrangement = self.dock_manager.saveState()  # tabs of one place, in order: where every pull request starts
        self.slots: dict[str, QWidget] = dict(self.docks)
        self._watch_splitters()
        self._style_docks()

        layout = QVBoxLayout(side)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(strip)
        layout.addWidget(self.dock_manager, 1)
        return side

    def _style_docks(self) -> None:
        """ADS's own look, with tabs a size up and the one in front of each place plain to see.

        Each tab is taller, its name larger and a little heavier, with room either side of it.
        The one in front stands a step apart from the strip it is in and is underlined in the
        theme's highlight, as the switches once were. ADS dims the names behind it to the
        theme's "light" colour, which in a dark theme is all but the background; here they are
        the words' own colour, a little faded. This is laid over ADS's style sheet, and laid over
        again whenever ADS loads it anew.
        """
        palette = QApplication.palette()
        words = palette.color(QPalette.ColorRole.WindowText)
        around = palette.color(QPalette.ColorRole.Window)
        front = around.lighter(135) if around.lightness() < 128 else around.darker(106)
        size = round(QApplication.font().pointSizeF() * 1.12, 1)
        own = self.dock_manager.styleSheet().split(OWN_STYLE)[0]
        self.dock_manager.setStyleSheet(
            own
            + OWN_STYLE
            + "ads--CDockWidgetTab { min-height: 30px; padding: 0 6px 0 14px;"
            " border-style: solid; border-color: palette(dark); border-width: 0 1px 2px 0; border-bottom-color: transparent; }"
            + f' ads--CDockWidgetTab[activeTab="true"] {{ background: {front.name()}; border-bottom-color: palette(highlight); }}'
            # No padding on the name itself: ADS sizes it by its words alone, and padding would cut them off.
            + f" ads--CDockWidgetTab QLabel {{ font-size: {size}pt; font-weight: 600;"
            f" color: rgba({words.red()}, {words.green()}, {words.blue()}, 0.68); }}"
            + ' ads--CDockWidgetTab[activeTab="true"] QLabel { color: palette(window-text); }'
        )

    def _github_panel(self) -> QWidget:
        """The GitHub panel: a strip for getting about GitHub over its stack of panes.

        The strip has what a browser tab would have given: back, forward, reload, and a way home.
        Its keys are taken away while you type in a terminal or read the details; see _scope_keys.
        """
        bar = self.bar = QToolBar()
        bar.setMovable(False)
        style = self.style()
        self._keys: list[tuple[QAction, QKeySequence]] = []

        def action(text: str, tip: str, run, icon=None, keys=None) -> QAction:
            made = QAction(style.standardIcon(icon), text, self) if icon else QAction(text, self)
            made.setToolTip(tip)
            made.triggered.connect(run)
            if keys:
                made.setShortcut(QKeySequence(keys))
                made.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
                self.addAction(made)
                self._keys.append((made, QKeySequence(keys)))
            bar.addAction(made)
            return made

        self.back = action("Back", "Back (Alt+Left)", lambda: self._browse("back"),
                           QStyle.StandardPixmap.SP_ArrowBack, Qt.Modifier.ALT | Qt.Key.Key_Left)
        self.forward = action("Forward", "Forward (Alt+Right)", lambda: self._browse("forward"),
                              QStyle.StandardPixmap.SP_ArrowForward, Qt.Modifier.ALT | Qt.Key.Key_Right)
        self.reload = action("Reload", "Reload (F5)", lambda: self._browse("reload"),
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
        self.address.setAccessibleName("Address of the page in the GitHub panel")
        bar.addWidget(self.address)

        self.outside = action("Open in browser", "Open this page in your usual browser", self._open_outside)
        self.close_action = action(
            "Close",
            "Close this pull request's panels (Ctrl+W). What you had open on GitHub is forgotten. "
            "A review in a terminal carries on.",
            self.close_row,
            keys=Qt.Modifier.CTRL | Qt.Key.Key_W,
        )

        # A line under the strip that fills as the GitHub pane loads. It keeps its place when idle,
        # so nothing below it jumps.
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        self.progress.setStyleSheet(
            "QProgressBar { border: 0; background: transparent; } QProgressBar::chunk { background: palette(highlight); }"
        )
        self.progress.setAccessibleName("How far the GitHub panel has loaded")

        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(bar)
        layout.addWidget(self.progress)
        layout.addWidget(self.stacks["github"], 1)
        return panel

    def _refresh_toggles(self) -> None:
        """Make the menu's switches those of the pull request on show: on for the panels on, and greyed out
        for the last one on, which stays. With no pull request on show there is nothing to switch."""
        can = self.panels_of(self.row)
        shown = self.shown() if self.row is not None else []
        self.panels_button.setEnabled(bool(can))
        for panel, button in self.toggles.items():
            button.setChecked(panel in shown)
            button.setEnabled(panel in can and shown != [panel])
            # A tab's close button is its switch: the last one on, and the welcome page's, have none.
            closable = button.isEnabled() and panel in shown
            wanted = MOVABLE | CLOSABLE if closable else MOVABLE
            if self.docks[panel].features() != wanted:
                self._arranging = True           # a tab redrawn without its close button is not one you closed
                try:
                    self.docks[panel].setFeatures(wanted)
                finally:
                    self._arranging = False
        self.list_toggle.setChecked(not self.list.isHidden())
        self._describe_list_toggle()

    def _refresh_bar(self) -> None:
        """Make the strip describe the GitHub panel's pane. With the panel turned off, it has none to describe."""
        view = self.github_view() or self.welcome
        browsing = view is not self.welcome
        self.back.setEnabled(browsing and view.history().canGoBack())
        self.forward.setEnabled(browsing and view.history().canGoForward())
        self.reload.setEnabled(browsing)
        self.home.setEnabled(browsing and bool(view.property("home")))
        self.outside.setEnabled(browsing)
        self.close_action.setEnabled(self.current is not None)
        url = view.url()
        shown = url.toString() if browsing and url.scheme() in ("http", "https") else ""
        self.address.setText(shown)
        self.address.setCursorPosition(0)        # show the start of a long address, not its tail
        self.address.setToolTip(shown)
        self._show_progress()
        self._scope_keys()

    def _focus_moved(self, _old, _new) -> None:
        self._scope_keys()

    def _scope_keys(self) -> None:
        """Give the strip its keys only where they cannot be meant for the page you are in.

        In a terminal every key is Claude Code's: Ctrl+W, F5 and the Alt arrows included.
        The details are one page of this app, with nothing to go back to or reload; there
        Ctrl+W still closes the pull request. The strip's buttons work whatever has the keyboard.
        """
        focused = QApplication.focusWidget()
        side = None
        for panel, slot in self.slots.items():
            if focused is not None and slot.isAncestorOf(focused):
                side = self.stacks[panel].currentWidget().property("side")
        in_terminal, in_details = side == "claude", side == "details"      # the details, or a Claude panel with no review
        for action, keys in self._keys:
            off = in_terminal or (in_details and action is not self.close_action)
            wanted = QKeySequence() if off else keys
            if action.shortcut() != wanted:
                action.setShortcut(wanted)

    def go_home(self) -> None:
        """Take the GitHub pane back to its pull request's own page, wherever it has wandered."""
        view = self.github_view()
        if view is not None and view.property("home"):
            view.setUrl(QUrl(view.property("home")))

    def _browse(self, how: str) -> None:
        """Go back or forward, or reload, in the GitHub panel's pane."""
        view = self.github_view()
        if view is not None and view is not self.welcome:
            getattr(view, how)()

    def _open_outside(self) -> None:
        view = self.github_view()
        if view is not None and view.url().scheme() in ("http", "https"):
            QDesktopServices.openUrl(view.url())

    # ------------------------------- remembering the layout and the zoom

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
        else:
            screen = QApplication.primaryScreen().availableGeometry()
            self.resize(int(screen.width() * 0.92), int(screen.height() * 0.9))
            self.splitter.setSizes([int(self.width() * LIST_SHARE), int(self.width() * (1 - LIST_SHARE))])
        if self._kept.get("list") is False:
            self._list_sizes = self.splitter.sizes()
            self.list.setHidden(True)

    def _save_state(self, *, layout: bool) -> None:
        """Write down the zoom, whether the list is put away, and each pull request's layout; and with
        `layout` the window's size and the divider's place as well.

        The zoom and the layouts are saved the moment they change, so that they survive the window
        being killed. The window's size is only read off it when it closes.
        """
        if not self.remember:
            return
        self._save_soon.stop()
        state = {key: value for key, value in self._kept.items() if key != "tabs"}
        state.update(
            zoom=dict(self.zoom),
            list=not self.list.isHidden(),
            layouts={row: {"panels": list(kept.panels), "docking": kept.arrangement} for row, kept in self.layouts.items()},
        )
        if layout:
            state["geometry"] = bytes(self.saveGeometry().toBase64()).decode()
            state["splitter"] = self._list_sizes if self.list.isHidden() and self._list_sizes else self.splitter.sizes()
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps(state), encoding="utf-8")
        except OSError:
            return        # not being remembered is no reason to stop working, or to refuse to close
        self._kept = state

    def closeEvent(self, event) -> None:  # noqa: N802
        self._capture()
        self._save_state(layout=True)
        super().closeEvent(event)

    def release(self) -> None:
        """Let go of every page before the browser profile they belong to. Qt insists on that order."""
        try:
            QApplication.instance().focusChanged.disconnect(self._focus_moved)
        except (RuntimeError, TypeError):
            pass
        self._save_soon.stop()
        self._taking_back.stop()
        self._status_soon.stop()
        for view in (self.list, self.welcome, *self.panes.values()):
            page = view.page()
            view.setPage(None)
            page.deleteLater()
        self.panes.clear()
        self.current = self.row = None
        # Carry the deletions out now, not whenever the event loop next turns: by then the profile may be gone.
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
        # Then the profile, with everything it holds open: its cookies, its cache, its browser's own processes.
        self.profile.deleteLater()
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


def _panes(colour: QColor) -> QIcon:
    """Four panes in a square, the first filled in: the picture for the menu of a pull request's panels.
    Drawn here, in the colour of the words around it, to sit beside the list's own picture."""
    side = 64
    picture = QPixmap(side, side)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    shade = QColor(colour)
    shade.setAlpha(110)
    painter.setPen(QPen(colour, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    for column, line in ((0, 0), (1, 0), (0, 1), (1, 1)):
        painter.setBrush(shade if (column, line) == (0, 0) else Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRect(8 + column * 26, 8 + line * 26, 22, 22), 5, 5)
    painter.end()
    return QIcon(picture)


def _sidebar(colour: QColor) -> QIcon:
    """A window with a pane down its left side, the usual picture for showing and hiding a sidebar.
    Drawn here, in the colour of the words around it, because themes name it in different ways."""
    side = 64
    picture = QPixmap(side, side)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    shade = QColor(colour)
    shade.setAlpha(110)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(shade)
    painter.drawRoundedRect(QRect(8, 12, 16, 40), 3, 3)                 # the side pane, filled in
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(colour, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawRoundedRect(QRect(6, 10, 52, 44), 7, 7)                 # the window
    painter.drawLine(QPointF(26, 12), QPointF(26, 52))                  # where the pane ends
    painter.end()
    return QIcon(picture)


def _css_colour(said) -> QColor | None:
    """A colour as a page's computed style gives it, "rgb(26, 31, 38)". None for anything else, or one you cannot see."""
    match = CSS_RGB.fullmatch(said.strip()) if isinstance(said, str) else None
    if match is None:
        return None
    red, green, blue = (min(int(part), 255) for part in match.group(1, 2, 3))
    if match.group(4) is not None and float(match.group(4)) == 0:
        return None
    return QColor(red, green, blue)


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
        found["panels"] = window.shown() if window.row is not None else []
        found["can_have"] = window.panels_of(window.row)
        found["github_address"] = window.github_view().url().toString()
        found["github_title"] = window.github_view().title()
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
