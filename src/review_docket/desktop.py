"""Review Docket as a desktop window: the list on the left, a pull request's panels on the right.

GitHub does not allow its pages inside another page, so a browser tab cannot show
the list and a pull request side by side. A window of our own can. It holds
browser views side by side; GitHub is the whole page of the one on the right, not
a frame inside the list, so GitHub's rule does not come into it.

When the window opens, the pull request that was beside the list when it last closed
is there again, with the panel that was in front, if it is still on the list. If not,
the list has the window to itself until a pull request is chosen. Every pull request
you open then has four panels of its own beside the list: its page on GitHub, its
Claude review, its details, and your notes on it. They are tabs, all in one place to begin with, drawn by
the Advanced Docking System (ADS, through PySide6-QtAds): a tab can be dragged out of
its row and dropped beside, above or below another panel, or onto another place as one
of its tabs, and the dividers between the places set their sizes. No panel can be
closed, or pulled out of the window. Each pull request keeps its own arrangement of
them. Each panel's page is a pane that is kept, so going back to a pull request shows
it exactly as you left it: where you were on GitHub, how far you had scrolled, a comment
half written. A panel's pane is only made once you can see it, because a Claude panel's
page starts a terminal. The list is the way to switch between pull requests, and the
tabs between one pull request's views. A button puts the list itself away, to give the
panels its room. Beside it, the strip says where the pull request on show stands, as
its row in the list does.

A Claude panel shows a page of this app that draws a Claude session's terminal (see
terminal.py), or, while the review's first pass is still running, what that pass
is doing. The session itself runs on the app's server, so the pane can come and
go without disturbing it. Before a pull request has a review, its Claude panel offers
to start one, or to connect a Claude Code session you already have. A pull request can
have several sessions: the panel's page lists them, to switch to another, and starts or
connects another in dialogs of its own. Each session has one pane, whichever pull
request shows it: one on several pull requests goes with the one on show. A Details
panel shows this app's own page about the pull request, and a Notes panel the page you
write your own notes on it in (see notes.py). That page saves as you type; before its pane
is closed, or the window, the window has it save anything it has not yet saved, and waits.

When a GitHub panel's page sends GitHub a change to a pull request, such as a review,
a comment or a merge, the window has the server fetch that pull request again a moment
later, and the list and the details show what it is now without waiting for a sync.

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

import itertools
import json
import math
import re
import sys
import time
import warnings
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse

import PySide6QtAds as ads
from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QEventLoop,
    QObject,
    QPointF,
    QProcess,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    qUncompress,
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
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineScript,
    QWebEngineSettings,
    QWebEngineUrlRequestInterceptor,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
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
from shiboken6 import isValid

from . import launcher

APP_NAME = "Review Docket"
LIST_SHARE = 0.42          # how much of the window the list takes until the divider is moved
KEEP_OPEN = 20             # how many pull requests keep their panes, unless the configuration says otherwise
KEPT_LAYOUTS = 400         # how many pull requests' layouts, and GitHub pages, are remembered from one run to the next

# The keys of the window's own commands. On Linux they are a browser's, with GNOME's F9 for a sidebar. A Mac's are
# Safari's and Finder's, since there the Option arrows move a word at a time and the F keys need fn. In Qt's names Ctrl
# is the Command key on a Mac and Meta its Control key, so Ctrl+W is ⌘W there and Ctrl+Meta+S is ⌃⌘S.
MAC = sys.platform == "darwin"
LINUX_KEYS = {
    "back": ("Alt+Left",),
    "forward": ("Alt+Right",),
    "reload": ("F5", "Ctrl+R"),            # either of the keys a browser reloads with
    "home": ("Alt+Home",),
    "close": ("Ctrl+W",),
    "find": ("Ctrl+F",),
    "address": ("Ctrl+L",),
    "list": ("F9",),
    "zoom in": ("Ctrl++", "Ctrl+="),
    "zoom out": ("Ctrl+-",),
    "actual size": ("Ctrl+0",),
}
MAC_KEYS = {
    **LINUX_KEYS,
    "back": ("Ctrl+[",),
    "forward": ("Ctrl+]",),
    "reload": ("Ctrl+R",),
    "home": ("Ctrl+Shift+H",),
    "list": ("Ctrl+Meta+S",),
    # Only a Mac has these, in its menu bar: see DocketWindow._mac_menus.
    "undo": ("Ctrl+Z",),
    "redo": ("Ctrl+Shift+Z",),
    "cut": ("Ctrl+X",),
    "copy": ("Ctrl+C",),
    "paste": ("Ctrl+V",),
    "select all": ("Ctrl+A",),
    "minimize": ("Ctrl+M",),
    "settings": ("Ctrl+,",),
    "find next": ("Ctrl+G",),
    "find previous": ("Ctrl+Shift+G",),
    "use selection": ("Ctrl+E",),
}
# The Edit menu's commands on a Mac: each one's name there, a box's method for it, and a page's action.
EDITS = {
    "undo": ("Undo", "undo", QWebEnginePage.WebAction.Undo),
    "redo": ("Redo", "redo", QWebEnginePage.WebAction.Redo),
    "cut": ("Cut", "cut", QWebEnginePage.WebAction.Cut),
    "copy": ("Copy", "copy", QWebEnginePage.WebAction.Copy),
    "paste": ("Paste", "paste", QWebEnginePage.WebAction.Paste),
    "select all": ("Select All", "selectAll", QWebEnginePage.WebAction.SelectAll),
}
HELP = "https://github.com/ormsbee/review-docket/blob/main/docs/using.md"
# A Mac's own pictures for buttons this window otherwise draws itself: SF Symbols, which Qt draws there in the desktop's
# colours, as Safari has them. Qt names its standard ones; any other is the symbol's own name.
SYMBOLS = {
    "back": QIcon.ThemeIcon.GoPrevious,
    "forward": QIcon.ThemeIcon.GoNext,
    "reload": QIcon.ThemeIcon.ViewRefresh,
    "home": QIcon.ThemeIcon.GoHome,
    "list": "sidebar.left",
    "previous": "chevron.up",
    "next": "chevron.down",
    "closer": "xmark",
    "outside": "arrow.up.forward.app",
}
# The GitHub strip's sizes: the pictures on its buttons, the padding round them, the height of the address inside its
# ring, and how round both are. Chrome's on Linux; on a Mac, Safari's smaller pictures, in a box 28 high.
STRIP_SIZES = {
    "linux": {"icon": 20, "padding": 5, "field": 26, "round": 15},
    "mac": {"icon": 16, "padding": 6, "field": 24, "round": 14},
}
# What a page "goes" to when it wants something of this window; see DocketWindow.answer.
SHELL = "/shell/"
ROW_PATH = "/shell/row"            # show a pull request beside the list, with one of its panels in front
TABS_PATH = "/shell/tabs"          # which review a pull request has, and so what its Claude panel shows
CHANGED_PATH = "/shell/changed"    # the page changed something that this app's other pages may be showing
BAR_PATH = "/shell/bar"            # the list's top bar is this tall, in these colours: the strip over the panels matches it
LINK_PATH = "/shell/link"          # a link clicked in a Claude terminal: to the pull request's GitHub tab, or your browser
BROWSER_PATH = "/shell/browser"    # open a page in your usual browser: an issue or pull request from the list of mentions
SESSION_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
ARRANGEMENT = re.compile(r"[A-Za-z0-9+/]{1,20000}={0,2}")      # ADS's record of the panels, as base64
SIZES = re.compile(r"<Sizes>[^<]*</Sizes>")                     # the sizes of the places, in that record
OTHER = "(other)"          # the pane for anything that is not one pull request's own
START = "claude-start:"    # a pull request's Claude pane while it has no review: start one, or connect a session
# Has a Notes page save what it has not yet saved, and says whether it did: see notes.js.
FLUSH = "window.reviewDocketFlush ? window.reviewDocketFlush() : true"
FLUSH_WAIT = 3_000         # milliseconds: the longest the window waits on Notes pages to save as it closes
STATUS_EVERY = 30_000      # how often, in milliseconds, the strip asks again where the pull request on show stands
# How often, in milliseconds, the window asks whether any Claude session has changed, as the list does: while one is
# at work, and while none is. A change has the strip ask again, for the mark on the Claude tab.
SESSIONS_EVERY = {True: 3_000, False: 15_000}
# The mark before the Claude tab's name, by what the session on the pull request's row is doing, as the row's own
# kinds name it. It takes the row's ration of color: a session at work pulses in the tab's own words' color, and
# only one waiting on you takes the list's iris. One stuck is amber, as a ring; one that failed is red. Any other
# kind, idle or stopped, has no mark.
MARKS = {
    "preparing": "busy", "running": "busy", "working": "busy",
    "ready": "for_you", "asking": "for_you", "done": "for_you",
    "quiet": "stuck",
    "failed": "failed",
}
# The list's own colors for them (app.css: --iris, --amber and --red), light and dark.
MARK_COLORS = {
    "for_you": {"light": "#4338ca", "dark": "#aca7ff"},
    "stuck": {"light": "#8a5a00", "dark": "#e0b458"},
    "failed": {"light": "#b4322a", "dark": "#f0877e"},
}
# The backgrounds of this app's pages that words in their highlight stand on, light and dark: --surface and --paper in
# static/app.css. A Mac's accent stands in for that highlight as far as it reads against them, at this contrast.
PAGE_GROUNDS = {"light": ("#fbfcfd", "#eef1f5"), "dark": ("#222a35", "#1a1f26")}
READABLE = 4.5
MARK_SHARE = 7 / 16        # how wide the mark is, as a share of a tab's icon: 7 pixels of 16, as the list's dot
TAB_PADDING = 14           # pixels of padding before a tab's name; after it, what leaves as much room there
BEHIND = 0.68              # how strong the name of a tab behind another is, against one in front
# Safari's tabs, as a Mac's are drawn here (see DocketWindow._safari_tabs): this tall, this far apart, this round.
SAFARI_TAB_HEIGHT = 22
SAFARI_TAB_GAP = 2
SAFARI_ROUNDING = 6
# The pulse of a session at work: as the list's, a fade to a quarter and back in 1.6 seconds, in this many steps.
PULSE_STEPS = 16
PULSE_STEP = 100           # milliseconds
STRIP_LEAST = 24           # the strip is never shorter than this, however far the list is zoomed out
# A pull request a GitHub panel changed is fetched again once its page has sent GitHub nothing more for this many
# milliseconds, for GitHub to have done what it was asked and for one thing you do that sends several to count once.
CHANGES_SETTLE = 4_000
CHANGES_WAIT_AT_MOST = 15_000   # however busy a page keeps, it is fetched no later than this after the first change
REFRESH_TIMEOUT = 120_000       # the server fetches it once a sync under way is done, which can take a while
READS = (b"GET", b"HEAD", b"OPTIONS")        # what a page sends to read, not to change anything
PULL_PAGE = re.compile(r"/([^/]+)/([^/]+)/pull/([0-9]{1,9})(/.*)?")
# Put in the list's page by this window: it tells the window how tall the page's top bar is, in the page's own
# pixels, the colours of the page, its words and the line under the bar, and how big the bar's words are (those
# of the group at its right, where the list's age is smaller), for the strip over the panels to match. It says so once the page has loaded, and again only when
# one of those changes: when the bar wraps onto another line as the list narrows, or the page goes from light to dark.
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
      font: parseFloat(getComputedStyle(document.getElementById("sync") || bar).fontSize),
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
# A pull request's panels, in the order of their tabs to begin with, and what each is called. Every pull
# request has all four, as tabs of one place at first, with the first in front. One with no Claude review
# to show has a Claude panel that offers to start one, or to connect a session.
PANELS = {"github": "GitHub", "claude": "Claude", "details": "Details", "notes": "Notes"}
FIRST_PANEL = next(iter(PANELS))
# Two of the panels, as tabs, went by other names for their first day. The zoom that day's window wrote down still counts.
ONCE_CALLED = {"history": "details", "review": "claude"}
# What a panel can do: be moved. Not be closed, and not float: no way out of the window is offered.
MOVABLE = ads.CDockWidget.DockWidgetFeature.DockWidgetMovable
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
    "notes": {"light": "#eef1f5", "dark": "#1a1f26"},
}
# A terminal is dark or light as the desktop is, or by the app's setting whatever the desktop is.
TERMINAL_BLANK = {"dark": "#12161c", "light": "#fbfcfd"}
TERMINAL_THEMES = ("auto", *TERMINAL_BLANK)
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

def keys_for(command: str) -> list[QKeySequence]:
    """The keys for one of the window's commands on this computer: see LINUX_KEYS and MAC_KEYS."""
    return [QKeySequence(each) for each in (MAC_KEYS if MAC else LINUX_KEYS)[command]]


def key_names(keys: list[QKeySequence]) -> str:
    """Keys as a tooltip says them: as a Mac draws them (⌘[) on a Mac, and elsewhere as they are written (Alt+Left)."""
    form = QKeySequence.SequenceFormat.NativeText if MAC else QKeySequence.SequenceFormat.PortableText
    return " or ".join(key.toString(form) for key in keys)


def same_site(url: str, base: str) -> bool:
    """Say whether `url` is a page of the app served at `base`."""
    there, here = urlparse(url), urlparse(base)
    return (there.scheme, there.hostname, there.port) == (here.scheme, here.hostname, here.port)


def of_pull_request(url: str, pull: str) -> bool:
    """Say whether `url` is a page of the pull request at `pull` on GitHub: the pull request itself, or a page
    under it, such as its files, its commits, or one comment. The owner and repository go by any case, as on GitHub."""
    there, home = urlparse(url), urlparse(pull)
    on_github = ("github.com", "www.github.com")
    if there.scheme != "https" or there.hostname not in on_github or home.hostname not in on_github or there.port not in (None, 443):
        return False
    path, base = there.path.rstrip("/").lower(), home.path.rstrip("/").lower()
    return bool(base) and (path == base or path.startswith(base + "/"))


def pull_request_at(url: str) -> tuple[str, int] | None:
    """The pull request a page on GitHub is of, as its repository and number: the pull request's own page, or
    one under it, such as its files or its commits. None for any other page."""
    there = urlparse(url)
    if there.scheme != "https" or there.hostname not in ("github.com", "www.github.com") or there.port not in (None, 443):
        return None
    found = PULL_PAGE.fullmatch(there.path)
    return (f"{found[1]}/{found[2]}", int(found[3])) if found else None


def may_show(url: str, base: str) -> bool:
    """Say whether a page may ask for `url` in a pane: GitHub itself, or a page of this app."""
    there = urlparse(url)
    return (there.scheme == "https" and there.hostname == "github.com") or same_site(url, base)


def to_reopen(url: str, base: str) -> bool:
    """Say whether a GitHub panel left on `url` should open on it again once its pane is gone: any web page but one
    of this app's, such as the one that sends the pane on to its pull request, which is passed through on the way.
    Not an address with a name and password in it either, which an address typed in the strip may not have.
    """
    there = urlparse(url)
    return (
        0 < len(url) <= 8000 and there.scheme in ("http", "https") and bool(there.hostname)
        and not (there.username or there.password) and not same_site(url, base)
    )


def typed_address(text: str) -> str | None:
    """The page that an address typed into the GitHub panel's strip asks for, or None if it asks for none.

    A web address goes as it is. One typed without its scheme, as github.com/openedx is, is taken for a
    secure one, as a browser takes it. Nothing but a web page is gone to: not a script, a file on this
    machine, or an address with a name and password in it. Words with spaces between them are not an
    address, and there is no search engine to hand them to.
    """
    text = text.strip()
    if not text:
        return None
    url = QUrl(text if "://" in text else "https://" + text, QUrl.ParsingMode.StrictMode)
    if not url.isValid() or url.scheme() not in ("http", "https") or not url.host() or url.userInfo():
        return None
    return url.toString()


def _luminance(colour: QColor) -> float:
    """How light a colour is to the eye, as WCAG measures it: 0 for black, 1 for white."""
    def channel(value: float) -> float:
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(colour.redF()) + 0.7152 * channel(colour.greenF()) + 0.0722 * channel(colour.blueF())


def _contrast(one: QColor, other: QColor) -> float:
    """How plainly one colour reads against another, as WCAG measures it: from 1 to 21, and 4.5 for words to read."""
    lighter, darker = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def accent_highlights(accent: QColor) -> dict[str, str]:
    """A Mac's accent colour as the highlight of this app's pages, and of the Claude tab's mark, in place of their indigo.

    For each of light and dark, it is the accent made darker or lighter, keeping its hue, just as far as words in it
    need to read against the pages' backgrounds (see PAGE_GROUNDS), as plainly as WCAG asks; the accent itself where they
    already do. With it, under "accent", the accent as it is, which the pages tint their highlighted rows with.
    """
    accent = QColor(accent.name())          # in plain sRGB, as the pages have it: a Mac may give it in a wider space
    found = {"accent": accent.name()}
    for scheme, grounds in PAGE_GROUNDS.items():
        colour = QColor(accent)
        for _ in range(60):
            if min(_contrast(colour, QColor(ground)) for ground in grounds) >= READABLE:
                break
            colour = colour.darker(106) if scheme == "light" else colour.lighter(106)
        found[scheme] = colour.name()
    return found


def accent_sheet(highlights: dict[str, str]) -> QWebEngineScript:
    """The script that gives one of this app's pages a Mac's accent colour (see accent_highlights) for its highlight.

    It adds a style sheet of its own as the page begins, before anything is drawn, laid over the page's
    own: the same colours, `--iris` and `--iris-wash`, for light and for dark.
    """
    light, dark, accent = highlights["light"], highlights["dark"], highlights["accent"]
    css = (
        f":root {{ --iris: {light}; --iris-wash: color-mix(in srgb, {accent} 12%, var(--surface)); }}"
        f" @media (prefers-color-scheme: dark) {{ :root {{ --iris: {dark}; --iris-wash: color-mix(in srgb, {accent} 25%, var(--surface)); }} }}"
    )
    script = QWebEngineScript()
    script.setName("review-docket-accent")
    script.setSourceCode(
        "(() => { const sheet = new CSSStyleSheet();"
        f" sheet.replaceSync({json.dumps(css)});"
        " document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet]; })();"
    )
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    return script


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


class ChangeHeard(QWebEngineUrlRequestInterceptor):
    """Hears a page send GitHub a change: a review, a comment, a merge, a label, anything but a read.

    `heard` is given the address of the page that sent it, which says the pull request it was made to. What the
    change is, and whether GitHub took it, are not looked into: fetching the pull request again says. Nor is where
    it was sent, which GitHub changes as it rebuilds its pages.

    Qt shows a page's interceptor only the requests that the profile's own interceptor, if it has one, left
    untouched: one that calls block() at all, even to let a request through, keeps it from the page's. So the
    window gives its profile none.
    """

    def __init__(self, heard, parent=None) -> None:
        super().__init__(parent)
        self._heard = heard

    def interceptRequest(self, info):  # noqa: N802 (Qt's naming)
        if bytes(info.requestMethod().data()).upper() in READS:
            return
        sent_to = info.requestUrl()
        if sent_to.scheme() == "https" and sent_to.host() == "github.com":
            # The page's address as it is now, even just after the page changed it itself: the pane's own
            # address catches up with that a moment later.
            self._heard(info.firstPartyUrl().toString())


class GitHubPage(QWebEnginePage):
    """A pull request's GitHub pane. Links that ask for a new browser tab stay in it.

    Each change its page sends GitHub is passed to `heard`, with the address of the page that sent it.
    """

    def __init__(self, profile: QWebEngineProfile, parent=None, heard=None) -> None:
        super().__init__(profile, parent)
        if heard is not None:
            self._changes = ChangeHeard(heard, self)      # the page's own, and gone with it
            self.setUrlRequestInterceptor(self._changes)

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
        # A link that asks for a new tab. It opens in the pane for odds and ends. (A link Claude printed asks the
        # window where it goes instead: see DocketWindow.follow_link.)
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

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self.updateGeometry()               # it asks for room for the whole of it at its new size
            self._fit()

    def _fit(self) -> None:
        shown = self.fontMetrics().elidedText(self._whole, Qt.TextElideMode.ElideRight, max(self.width(), 0))
        if super().text() != shown:
            super().setText(shown)          # which can lay the strip out again, and fit this anew, before it returns
        self.setToolTip(self._whole if super().text() != self._whole else "")


class AddressBox(QLineEdit):
    """The GitHub panel's address: where its page is, to read and to copy, and a place to type another to go to.

    It works as Chrome's does. A click into it picks out the whole address, ready to be typed over; a
    click once the keyboard is there puts the cursor where you click, and a drag picks out what it
    passes over. Enter goes to what you typed, and Escape puts the page's own address back. While you
    type, the page's comings and goings do not overwrite what you typed; leave the box without pressing
    Enter and the page's own address comes back.
    """

    def __init__(self, go, parent=None) -> None:
        super().__init__(parent)
        self._page_address = ""            # where the page is, as the box last heard
        self._pick_all = False             # set by a click that brought the keyboard here: see mouseReleaseEvent
        self.returnPressed.connect(go)

    def show_address(self, address: str) -> None:
        """Have the box say where the page is, unless you are typing another address there."""
        self._page_address = address
        if self.hasFocus() and (self.isModified() or self.text() == address):
            return              # you are typing there, or it says so already: what is picked out stays picked out
        self._put_back()

    def _put_back(self) -> None:
        self.setText(self._shown())            # which also has it count as not typed in
        self.setCursorPosition(0)              # show the start of a long address, not its tail
        self.setToolTip(self._page_address)

    def _shown(self) -> str:
        """The address as the box says it: on a Mac while you are not in it, as Safari does, without https://."""
        if MAC and not self.hasFocus() and self._page_address.startswith("https://"):
            return self._page_address.removeprefix("https://")
        return self._page_address

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt's naming)
        if MAC and self.text() != self._page_address and not self.isModified():
            self.setText(self._page_address)   # the whole of it, to edit and to copy: see _shown
        super().focusInEvent(event)            # which picks it all out for the Tab key, or a key such as Ctrl+L
        self._pick_all = event.reason() == Qt.FocusReason.MouseFocusReason

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        # The click that brought the keyboard here has put the cursor where it was. Unless it dragged
        # over some of the address, it picks out the whole of it.
        if self._pick_all and not self.hasSelectedText():
            self.selectAll()
        self._pick_all = False

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        # Not for the box's own menu, or a while in another window: what you typed is still wanted then.
        if event.reason() not in (Qt.FocusReason.PopupFocusReason, Qt.FocusReason.ActiveWindowFocusReason):
            self._put_back()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            self._put_back()
            self.selectAll()
            return
        super().keyPressEvent(event)


class FindBar(QFrame):
    """The GitHub panel's find, as Chrome's is: a box at the top right of its page, opened with Ctrl+F.

    What you type is looked for as you type it. Every place it is on the page is marked, the one you
    are at more strongly, and the box says which of them that is and how many there are. Enter goes
    on to the next and Shift+Enter back to the one before, as its arrows do. Case does not count, as
    in Chrome. Escape or its cross closes the box, takes the marks off the page, and gives the
    keyboard back to the page.

    It finds in one pane, the one in front when it opened: another pane coming in front of that one
    closes it (see DocketWindow._github_pane_changed). It floats over the page, rather than taking
    a line of its own, so that the page does not jump down as it opens.
    """

    WIDTH = 380            # as wide as Chrome's, in a panel with the room for it
    MARGIN = 20            # from the right of the page, clear of its scroll bar

    def __init__(self, over: QWidget, parent: QWidget) -> None:
        super().__init__(parent)
        self._over = over                                # what it floats over: the GitHub panel's stack of panes
        self.view: QWebEngineView | None = None          # the pane it finds in while it is open
        self.setObjectName("find")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 3, 4, 3)
        row.setSpacing(0)
        self.field = QLineEdit()
        self.field.setFrame(False)
        self.field.setPlaceholderText("Find in page")
        self.field.setAccessibleName("Find in the GitHub panel's page")
        self.field.setMinimumWidth(60)
        self.field.textChanged.connect(lambda _text: self.find())
        self.field.installEventFilter(self)              # for Enter, Shift+Enter and Escape
        row.addWidget(self.field, 1)
        self.count = QLabel()
        self.count.setAccessibleName("Which match this is, of how many")
        row.addWidget(self.count)
        rule = QFrame()
        rule.setObjectName("rule")
        rule.setFixedSize(1, 20)
        row.addSpacing(6)
        row.addWidget(rule)
        row.addSpacing(4)
        self.previous = self._button("Previous match (Shift+Enter)", lambda: self.find(backward=True))
        self.next = self._button("Next match (Enter)", self.find)
        self.closer = self._button("Close (Escape)", self.close_find)
        for button in (self.previous, self.next, self.closer):
            row.addWidget(button)
        self._show_count(0, 0)
        over.installEventFilter(self)                    # to keep to its top right as it moves and changes size
        self.hide()

    def _button(self, tip: str, run) -> QToolButton:
        button = QToolButton()
        button.setToolTip(tip)
        button.setAccessibleName(tip.split(" (")[0])
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)    # the keyboard stays in the box while they are clicked
        button.setIconSize(QSize(16, 16))
        button.clicked.connect(lambda _checked=False: run())
        return button

    def restyle(self, words: QColor) -> None:
        """Draw the box in the window's colors, its buttons as the strip's are. Done again when the desktop goes from light to dark."""
        tint = f"{words.red()}, {words.green()}, {words.blue()}"
        self.setStyleSheet(
            "#find { background: palette(window); border: 1px solid palette(mid); border-radius: 8px; }"
            "#find QLineEdit { background: transparent; border: 0; padding: 4px 0; }"
            f"#find QLabel {{ color: rgba({tint}, 0.6); padding: 0 2px 0 8px; }}"
            "#find #rule { background: palette(mid); }"
            "#find QToolButton { border: 0; border-radius: 13px; padding: 5px; background: transparent; }"
            f"#find QToolButton:hover:enabled {{ background: rgba({tint}, 0.09); }}"
            f"#find QToolButton:pressed:enabled {{ background: rgba({tint}, 0.16); }}"
        )
        for name, icon in _symbols(_finding(words)).items():
            getattr(self, name).setIcon(icon)

    def open_on(self, view: QWebEngineView) -> None:
        """Open the box on a pane, or come back to it there. The keyboard comes to it, with what was typed before picked out."""
        if self.view is not view:
            self._let_go()
            self.view = view
            view.page().findTextFinished.connect(self._found)
            view.loadStarted.connect(self._new_page)
            if self.field.text():
                self.find()                              # what was typed before, marked on this page
        self._place()
        self.show()
        self.raise_()
        self.field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.field.selectAll()

    def close_find(self) -> None:
        """Close the box and take its marks off the page. The keyboard, if it was in the box, goes back to the page."""
        focused = QApplication.focusWidget()
        if focused is not None and self.isAncestorOf(focused):
            # Before the box is hidden: Qt would pass the keyboard on as the Tab key does, into some page's first box.
            if self.view is not None and isValid(self.view):
                self.view.setFocus()
            else:
                focused.clearFocus()
        self._let_go()
        self.hide()

    def find(self, backward: bool = False) -> None:
        """Look for what is typed in the pane: from the top for words just typed, and to the next or the one before for the same words again."""
        view = self.view
        if view is None or not isValid(view):
            return
        text = self.field.text()
        if not text:
            view.page().findText("")                     # nothing to look for: the marks go
            self._show_count(0, 0)
        elif backward:
            view.page().findText(text, QWebEnginePage.FindFlag.FindBackward)
        else:
            view.page().findText(text)

    def _found(self, result) -> None:
        self._show_count(result.activeMatch(), result.numberOfMatches())

    def _show_count(self, at: int, of: int) -> None:
        self.count.setText(f"{at}/{of}" if self.field.text() else "")
        for button in (self.previous, self.next):
            button.setEnabled(of > 0)

    def _new_page(self) -> None:
        # The page goes, and its marks with it. Enter, or an arrow, looks again on the new one.
        self.count.clear()
        for button in (self.previous, self.next):
            button.setEnabled(bool(self.field.text()))

    def _let_go(self) -> None:
        """Stop finding in the pane, and take the marks off it."""
        view, self.view = self.view, None
        self.count.clear()
        if view is not None and isValid(view):
            view.page().findTextFinished.disconnect(self._found)
            view.loadStarted.disconnect(self._new_page)
            view.page().findText("")

    def _place(self) -> None:
        """Keep to the top right of the page, as wide as Chrome's where there is the room for it, and narrower where there is not."""
        room = self._over.geometry()                     # in the panel's terms, as the box is
        width = max(min(self.WIDTH, room.width() - 2 * self.MARGIN), self.minimumSizeHint().width())
        height = self.sizeHint().height()
        self.setGeometry(room.right() + 1 - self.MARGIN - width, room.top() + 6, width, height)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt's naming)
        kind = event.type()
        if watched is self._over and kind in (QEvent.Type.Resize, QEvent.Type.Move):
            if not self.isHidden():
                self._place()
        elif watched is self.field and kind == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.find(backward=bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
                return True
            if event.key() == Qt.Key.Key_Escape:
                self.close_find()
                return True
        return False


class Overlaid(QObject):
    """Keeps a widget lying along the top edge of another, over the line just above it, as the other moves and changes
    size: on a Mac, the GitHub panel's loading line, over the hairline under its strip (see DocketWindow._github_panel)."""

    def __init__(self, widget: QWidget, over: QWidget, height: int) -> None:
        super().__init__(widget)
        self._widget, self._over, self._height = widget, over, height
        over.installEventFilter(self)

    def place(self) -> None:
        room = self._over.geometry()                     # in their parent's terms, as the widget's are
        self._widget.setGeometry(room.x(), room.y() - 1, room.width(), self._height)
        self._widget.raise_()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt's naming)
        if watched is self._over and event.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show):
            self.place()
        return False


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


class Pinches(QObject):
    """Has a pinch on a touchpad zoom the page it is over, as Ctrl and the wheel do, and not magnify it.

    Left to itself, Chromium takes a pinch for a magnifying glass: what is on show gets bigger, but the
    page's zoom does not change and nothing says that anything has, and the page's next load puts it
    back at its own size. Following a link from a Claude terminal to its GitHub panel is such a load.
    As a zoom, a pinch lasts: the window remembers it for every page of the kind, as it does a zoom
    with the keys.

    A pinch goes to the widget inside a view that draws its page, which Qt makes anew whenever the
    view goes to another site. Each view is watched, and so each widget it is given.

    On a Mac it hands on a swipe too, to go back or forward. Qt has one only where the touchpad is set
    to swipe between pages with three fingers: one with two is only scrolling to Qt, and its web view
    does not say whether the page scrolled, which is how Safari tells a swipe from a scroll sideways.
    """

    def __init__(self, zoom, parent=None, swipe=None) -> None:
        super().__init__(parent)
        self._zoom = zoom          # called with the view and how much bigger a step of a pinch makes it: 0.1 for a tenth
        self._swipe = swipe        # called with the view and the way a swipe went: 0 degrees to the right, 180 to the left

    def watch(self, view: QWebEngineView) -> None:
        view.installEventFilter(self)
        if view.focusProxy() is not None:
            view.focusProxy().installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt's naming)
        kind = event.type()
        if kind == QEvent.Type.ChildPolished and isinstance(watched, QWebEngineView):
            event.child().installEventFilter(self)          # a new widget for its page: see above
        elif kind == QEvent.Type.NativeGesture and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
            view = watched if isinstance(watched, QWebEngineView) else watched.parentWidget()
            if isinstance(view, QWebEngineView):
                self._zoom(view, event.value())
                event.accept()                               # or Qt hands it on to the view, which would count it again
                return True                                  # Chromium's magnifying glass never sees it
        elif (
            kind == QEvent.Type.NativeGesture and self._swipe is not None
            and event.gestureType() == Qt.NativeGestureType.SwipeNativeGesture
        ):
            view = watched if isinstance(watched, QWebEngineView) else watched.parentWidget()
            if isinstance(view, QWebEngineView):
                self._swipe(view, event.value())
                event.accept()
                return True
        return False


class FocusFollowsMouse(QObject):
    """Gives the keyboard to the page the pointer comes into, with `focus_follows_mouse` under [desktop].

    Each view is watched: Qt tells a view the pointer has come in even when it lands on the widget inside that
    draws its page. What the window lets it take, and what it does not, is in follow_pointer.
    """

    def __init__(self, window: DocketWindow) -> None:
        super().__init__(window)
        self._window = window

    def watch(self, view: QWebEngineView) -> None:
        view.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt's naming)
        if event.type() == QEvent.Type.Enter and isinstance(watched, QWebEngineView):
            self._window.follow_pointer(watched)
        return False


def _kept_arrangements(kept: dict) -> dict[str, str]:
    """How each pull request's panels were arranged, as an earlier run wrote it down, least recently shown first.

    An arrangement is ADS's own record of the panels (which place each is in, which tab is in front
    in each place, and their sizes), as base64, kept under "docking" in each pull request's layout.
    Anything damaged is left out. So is anything from before ADS, which ADS cannot read, and the
    panels each pull request once had turned on: every pull request has all of them now.
    """
    layouts = kept.get("layouts")
    found: dict[str, str] = {}
    for row, layout in (layouts.items() if isinstance(layouts, dict) else ()):
        arrangement = layout.get("docking") if isinstance(layout, dict) else None
        if isinstance(arrangement, str) and ARRANGEMENT.fullmatch(arrangement):
            found[row] = arrangement
    return found


def _kept_left_on(kept: dict, base: str) -> dict[str, str]:
    """The page each pull request's GitHub panel was left on, as an earlier run wrote it down under "left_on", least
    recently shown first. Only pages that to_reopen allows are taken, and nothing damaged.
    """
    left_on = kept.get("left_on")
    return {
        row: address
        for row, address in (left_on.items() if isinstance(left_on, dict) else ())
        if 0 < len(row) <= 300 and isinstance(address, str) and to_reopen(address, base)
    }


def _kept_beside(kept: dict) -> tuple[str, str] | None:
    """The pull request that was beside the list when the window last closed, and the panel that was in front of it,
    as that run wrote them down under "beside". None if nothing was, or if what was written is damaged. A panel
    that is not one of today's is taken for the first.
    """
    beside = kept.get("beside")
    row = beside.get("row") if isinstance(beside, dict) else None
    if not isinstance(row, str) or not 0 < len(row) <= 300:
        return None
    tab = beside.get("tab")
    return row, tab if isinstance(tab, str) and tab in PANELS else FIRST_PANEL


class DocketWindow(QMainWindow):
    def __init__(
        self, base: str, data_dir: Path, keep_open: int = KEEP_OPEN, terminal_theme: str = "auto", config_path: Path | None = None,
        focus_follows_mouse: bool = False,
    ) -> None:
        super().__init__()
        self.base = base
        self.config_path = config_path          # the configuration file, for a Mac's Settings: see open_settings
        self.keep_open = max(keep_open, 1)
        self.terminal_theme = terminal_theme if terminal_theme in TERMINAL_THEMES else "dark"
        self._state_path = data_dir / "desktop" / "window.json"
        self.remember = True               # turned off for a self-check, which sets a layout of its own
        self._kept = self._read_state()
        # How far each kind of view is zoomed. The GitHub panes share one size, the terminals another,
        # the details a third and the notes a fourth: a size suits your eyes, not one page.
        kept_zoom = self._kept.get("zoom")
        kept_zoom = {ONCE_CALLED.get(side, side): zoom for side, zoom in kept_zoom.items()} if isinstance(kept_zoom, dict) else {}
        self.zoom = {side: _a_zoom(kept_zoom.get(side)) for side in SIDES}
        if "details" not in kept_zoom:
            self.zoom["details"] = self.zoom["list"]       # both are this app's own pages: they start alike
        if "notes" not in kept_zoom:
            self.zoom["notes"] = self.zoom["details"]      # and so are the notes
        # How each pull request's panels were last arranged, least recently shown first. One left as
        # they all start, tabs of one place with GitHub in front, needs no remembering.
        self.arrangements: dict[str, str] = _kept_arrangements(self._kept)
        # The page each pull request's GitHub panel was left on, least recently shown first, for its pane to open on
        # once it has been closed: to make room for others, or with the window. One left on its pull request's own
        # page, where a new pane starts anyway, needs no remembering.
        self.left_on: dict[str, str] = _kept_left_on(self._kept, base)
        # The pull request that was beside the list when the window last closed, and its panel in front, to open
        # again once the server says it is still on the list: see reopen. None once anything has been shown.
        self._reopening: tuple[str, str] | None = _kept_beside(self._kept)
        # The session each pull request's Claude panel shows. One with no review offers to start one there.
        self.review: dict[str, str] = {}
        # The session a pull request's Claude panel last said was taken off it, which the list's word does not bring back.
        self.taken_off: dict[str, str] = {}
        # Where each pull request is on GitHub, as the server or the list says it: to tell a link to it from any other,
        # and for its GitHub panel to start at, rather than at this app's way there (see _open).
        self.addresses: dict[str, str] = {}
        self._zooming = False              # set while this window changes a zoom itself
        self._pinched: float | None = None  # the zoom a pinch has come to, unrounded: see pinch
        self.pinches = Pinches(self.pinch, self, swipe=self.swiped if MAC else None)
        # With focus_follows_mouse, the page the pointer comes into takes the keyboard: see follow_pointer.
        self.pointer_focus = FocusFollowsMouse(self) if focus_follows_mouse else None
        self._arranging = False            # set while this window moves the panels itself
        self._arranged_for: str | None = None           # the pull request whose arrangement the panels have
        self._keyboard_follows = False     # set while a tab you chose takes the keyboard from the one it covers
        self._left = None                  # a place whose tab in front has just been dragged away
        # The places the panels were in when last looked at, by the number each was given when it was made,
        # to tell one a drag has just made or moved: see _note_places.
        self._places: set[int] = set()
        self._place_numbers = itertools.count(1)
        # The list's top bar, as its page last said it is: its height in the page's own pixels, and its colours.
        # The strip over the panels matches it, at the list's zoom. None until the page has said.
        self._list_bar: dict | None = None
        # The divider's place while the list and the panels were both on show: before either was put away.
        self._sizes: list[int] | None = None
        self._widened = False              # set once the panels have first come beside the list: see _widen_for_panels
        self._told_panels: list[str] = []               # the panels the list was last told you can see
        self.setWindowTitle(APP_NAME)
        # On a Mac the title bar has no colour of its own: the window's shows through it, and this window paints that
        # strip the colour of the list's top bar, so the two read as one band, as a Mac app's title bar and toolbar do.
        # Everything else stays below it, clear of the buttons at its left, and the title bar still moves the window.
        self._title_band: QColor | None = None
        if MAC:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)          # PySide warns of an older name for the same flag
                self.setWindowFlag(Qt.WindowType.ExpandedClientAreaHint, True)
            self.setWindowFlag(Qt.WindowType.NoTitleBarBackgroundHint, True)
        # On a Mac, its accent colour is the highlight: of this app's pages, the Claude tab's mark, the tab in front,
        # and the box being typed in (see accent_highlights). Elsewhere the pages keep their indigo, and the window
        # the desktop's highlight. It is read as the window opens.
        self._accents = accent_highlights(QApplication.palette().color(QPalette.ColorRole.Accent)) if MAC else None
        self._mark_colours = {**MARK_COLORS, "for_you": self._accents} if self._accents else MARK_COLORS
        self._highlight = self._accents["accent"] if self._accents else "palette(highlight)"

        # One browser profile for every view, kept with the rest of this machine's data.
        self.profile = QWebEngineProfile("review-docket", self)
        self.profile.setPersistentStoragePath(str(data_dir / "desktop" / "profile"))
        self.profile.setCachePath(str(data_dir / "desktop" / "cache"))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)

        # The panes, least recently shown first: one for each panel that has been seen, and one for
        # odds and ends. Each panel has a stack of its own, holding that kind of pane for every pull
        # request, and a blank for a panel whose pane has not been made: one behind another as a tab,
        # never yet seen. `self.row` is the pull request on show, and `self.current` the pane in front:
        # the one last asked for. With none, nothing is beside the list.
        self.panes: dict[str, QWebEngineView] = {}
        self.current: str | None = None
        self.row: str | None = None
        self.stacks = {panel: QStackedWidget() for panel in PANELS}
        self.blanks = {panel: QWidget() for panel in PANELS}
        # Notes panes taken out of the window that are saving what they have not yet saved, by id: see _discard.
        self._going: dict[int, QWebEngineView] = {}
        for panel, stack in self.stacks.items():
            stack.addWidget(self.blanks[panel])

        self.list = QWebEngineView()
        list_page = ListPage(self.profile, self, self.list)
        list_page.scripts().insert(in_desktop_flag())
        list_page.scripts().insert(bar_watch())
        if self._accents:
            list_page.scripts().insert(accent_sheet(self._accents))
        self.list.setPage(list_page)
        self._tint(self.list, "list")
        self.list.loadFinished.connect(lambda _ok: self._tell_list())
        self._keep_zoom(self.list, "list")
        if self.pointer_focus:
            self.pointer_focus.watch(self.list)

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
        # What the session on the row of the pull request on show is doing, as the server last said it: its kind,
        # and its words. None with no session, or nothing on show. The Claude tab's mark says it.
        self.claude: dict | None = None
        self._marked: str | None = None                # the mark the tab has: one of MARKS' values, or None
        self._pulse = QTimer(self)
        self._pulse.setInterval(PULSE_STEP)
        self._pulse.timeout.connect(self._step_pulse)
        self._pulse_step = 0
        # The server's count of changes to Claude sessions, last time it was asked: when it moves, the strip asks again.
        self._sessions_seen: str | None = None
        self._released = False             # set once the window has let go of its pages: nothing is asked after that
        self._sessions_soon = QTimer(self)
        self._sessions_soon.setSingleShot(True)
        self._sessions_soon.timeout.connect(self._ask_sessions)
        self._sessions_soon.start(0)
        # The pull requests a GitHub panel has sent GitHub a change to, as (repository, number), for the server to
        # fetch again once the panels have been quiet a moment: see heard_change.
        self._changed: set[tuple[str, int]] = set()
        self._changes_began = 0.0
        self._changes_settle = QTimer(self)
        self._changes_settle.setSingleShot(True)
        self._changes_settle.setInterval(CHANGES_SETTLE)
        self._changes_settle.timeout.connect(self._fetch_changed)
        # No panel can be dragged out of the window, but should one get out anyway, this puts it back.
        self.keep_inside = KeepInside(self)
        self._taking_back = QTimer(self)
        self._taking_back.setInterval(150)
        self._taking_back.timeout.connect(self._take_back)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        if MAC:
            # A Mac's divider is a line, as its own apps draw it. Qt draws a handle one pixel wide as one, and still
            # gives it a few pixels either side to be dragged by.
            self.splitter.setHandleWidth(1)
        self.splitter.addWidget(self.list)
        self.beside = self._beside()
        self.splitter.addWidget(self.beside)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.setCentralWidget(self.splitter)

        self.zoom_in = self._command("Zoom In", lambda: self.step_zoom(1), "zoom in")
        self.zoom_out = self._command("Zoom Out", lambda: self.step_zoom(-1), "zoom out")
        self.actual_size = self._command("Actual Size", lambda: self.step_zoom(0), "actual size")
        if MAC:
            self._mac_menus()
        # Follow the desktop if it goes from light to dark, or back, while the window is open. On GNOME, Qt says the
        # scheme has changed a moment before the window has the new scheme's colors, which come with a change of
        # palette of their own (see changeEvent). Either has the window tinted again, once the event that said so is done.
        self._retint = QTimer(self)
        self._retint.setSingleShot(True)
        self._retint.setInterval(0)
        self._retint.timeout.connect(self._tint_all)
        QApplication.styleHints().colorSchemeChanged.connect(self._scheme_changed)
        # The strip's keys belong to wherever you are typing; see _scope_keys.
        QApplication.instance().focusChanged.connect(self._focus_moved)

        self._restore()
        self._arrange()
        self._refresh_list_toggle()
        self._refresh_bar()
        self.list.setUrl(QUrl(base))
        # The keyboard starts with the list, where its keys are. Left to itself, Qt gives it to the
        # first thing that can take it, which is the address in the strip.
        self.list.setFocus()

    # ------------------------------------------------------------- panes

    def view(self) -> QWidget:
        """The pane in front: the one last asked for. With nothing beside the list, the list itself."""
        return self.panes[self.current] if self.current in self.panes else self.list

    def github_view(self) -> QWebEngineView | None:
        """The pane the GitHub panel holds: a pull request's page, or the pane for odds and ends.

        None while it holds none: with nothing beside the list, or while the GitHub page of the
        pull request on show has not been made, because its tab has not yet been in front.
        """
        view = self.stacks["github"].currentWidget()
        return view if isinstance(view, QWebEngineView) else None

    def side(self) -> str:
        """The kind of page in front: 'github', 'claude' for a terminal, 'details', 'notes', or 'list' with nothing beside the list."""
        return self.view().property("side") or "github"

    def tab(self) -> str | None:
        """The panel in front, of the pull request on show. None when nothing of a pull request's is."""
        return self.view().property("tab") if self.current in self.panes else None

    def shown(self) -> list[str]:
        """The panels on show: all of them for a pull request, and GitHub's alone for a page that is no pull request's."""
        return list(PANELS) if self.row is not None else [FIRST_PANEL]

    def visible(self) -> list[str]:
        """The panels you can see: those on show that are in front of their place. None with nothing beside the list."""
        if self.current is None:
            return []
        return [panel for panel in self.shown() if not self.docks[panel].isClosed() and self.docks[panel].isCurrentTab()]

    def arrangement_of(self, row: str) -> str:
        """How a pull request's panels were last arranged, as ADS wrote it down. Empty for tabs of one place, as at first."""
        return self.arrangements.get(row, "")

    def _pane_of(self, row: str, panel: str) -> tuple[str, str]:
        """The key of a pull request's pane for a panel, and the address of this app's page it starts at."""
        place = quote(row, safe="")
        if panel == "claude" and row in self.review:
            # A session's own pane, which says which pull request's panel it is in: a session can be on several.
            return f"claude:{self.review[row]}", f"{self.base}/session/{self.review[row]}/terminal?pr={place}"
        if panel == "claude":
            # No review to show: this app's page that offers to start one, or to connect a session of yours.
            return f"{START}{row}", f"{self.base}/pr/{place}/claude"
        if panel == "details":
            return f"details:{row}", f"{self.base}/pr/{place}"
        if panel == "notes":
            return f"notes:{row}", f"{self.base}/pr/{place}/notes"
        # The app's own way to the pull request: it sends the pane on to GitHub. A new pane goes straight to GitHub when
        # the pull request's address is known: see _open.
        return f"github:{row}", f"{self.base}/pr/{place}/github"

    def show_row(self, row: str, panel: str | None = None, *, address: str | None = None, exact: bool = False) -> None:
        """Show a pull request beside the list, with its panels arranged as they were left.

        Naming a `panel` puts that one in front; otherwise the one you were last in comes to the
        front again. A pane that is already open is shown as it was left; that is the point of
        keeping it. `exact` with an `address` is for a link to one particular comment on GitHub,
        which is gone to even so.
        """
        asked = panel in PANELS
        before = list(self.panes)                         # least recently shown first
        keys = {each: self._pane_of(row, each)[0] for each in PANELS}
        if asked:
            front = panel
        elif self.row == row and self.tab() in PANELS:
            front = self.tab()                           # asked again for what is on show: the front stays where it is
        else:
            # Back to a pull request: the panel you were last in is in front again.
            used = [each for each in PANELS if keys[each] in before]
            front = max(used, key=lambda each: before.index(keys[each])) if used else FIRST_PANEL
        if panel == "github" and exact and address:
            view = self.pane(keys["github"], "github", row=row, tab="github", home=self._pane_of(row, "github")[1])
            if view.url().toString() != address:
                view.setUrl(QUrl(address))
        else:
            self._open(row, front)
        # The page that offered to start a review or connect a session has done its work once there is one.
        stale = self.panes.pop(f"{START}{row}", None) if row in self.review else None
        typing_there = stale is not None and self._has_keyboard(stale)
        self._bring(row, [keys[each] for each in PANELS if each != front and keys[each] in self.panes] + [keys[front]])
        if stale is not None:
            self._discard(stale, typing_there)
        if asked and panel == "claude":
            self.view().setFocus()   # a terminal is for typing in: asked for by name, the keys go to it at once

    def _open(self, row: str, panel: str) -> QWebEngineView:
        """A pull request's pane for one of its panels: the one already open, or one made now and sent to its page."""
        key, home = self._pane_of(row, panel)
        if key in self.panes:
            view = self.panes[key]
            if key.startswith("claude:") and view.property("row") != row:
                self._rehome(view, row, home)
            return view
        # A Claude panel with no review holds one of this app's own pages, not a terminal: it looks and zooms like the details.
        view = self.pane(key, "details" if key.startswith(START) else panel, row=row, tab=panel, home=home)
        # A GitHub panel opens on the page it was left on, if it was left on any but its pull request's own, or on that.
        # Where that is known it goes straight there, and otherwise by this app's way to it, which sends it on. Home is
        # always the app's way, which goes wherever the pull request is now.
        if panel == "github":
            own = self.addresses.get(row, "")
            view.setUrl(QUrl(self.left_on.get(row, own if pull_request_at(own) is not None else home)))
        else:
            view.setUrl(QUrl(home))
        return view

    def _rehome(self, view: QWebEngineView, row: str, home: str) -> None:
        """Move a session's pane to another pull request that has the session, and have its page say so.

        Its page is loaded again for that pull request: its list of sessions is that pull request's,
        and links Claude prints go to its GitHub tab. The terminal is the same one, joined again.
        """
        view.setProperty("row", row)
        view.setProperty("home", home)
        view.setUrl(QUrl(home))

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
                page = GitHubPage(self.profile, view, heard=self.heard_change)
            else:
                page = AppPage(self.profile, self, key, QUrl(home).path(), view)
                page.scripts().insert(in_desktop_flag())
                if self._accents:
                    page.scripts().insert(accent_sheet(self._accents))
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
            if self.pointer_focus:
                self.pointer_focus.watch(view)
            view.setProperty("panel", tab or side)     # the panel whose stack it is in
            view.urlChanged.connect(lambda _url, view=view: self._refresh_bar() if view is self.github_view() else None)
            if side == "github" and row is not None:
                view.urlChanged.connect(lambda url, row=row: self._note_left_on(row, url.toString()))
            view.loadFinished.connect(lambda _ok, view=view: self._refresh_bar() if view is self.github_view() else None)
            view.loadStarted.connect(lambda view=view: self._loading(view, 1))
            view.loadProgress.connect(lambda percent, view=view: self._loading(view, percent))
            view.loadFinished.connect(lambda _ok, view=view: self._loading(view, 100))
            self.stacks[tab or side].addWidget(view)
            self.panes[key] = view
        return view

    def _bring(self, row: str | None, keys: list[str]) -> None:
        """Put panes on show, the last of `keys` in front, and have everything around them say so."""
        self._reopening = None                             # something is on show now: last time's does not open over it
        if row != self._arranged_for:
            self._capture()                                # how the one going away was arranged
        if row != self.row:
            self._show_status(None)                        # what the strip said was the one going away's
            QTimer.singleShot(0, self._ask_status)         # once it is on show
        for key in keys:
            self.panes[key] = self.panes.pop(key)          # most recently shown goes last
        self.current = keys[-1]
        self.row = row
        if row is not None and row in self.arrangements:
            self.arrangements[row] = self.arrangements.pop(row)      # and so does its arrangement
        if row is not None and row in self.left_on:
            self.left_on[row] = self.left_on.pop(row)                # and the page its GitHub panel was left on
        self._arrange()
        self._trim()
        self._refresh_bar()
        self._tell_list()

    def _arrange(self) -> None:
        """Show the panels of what is on show, each with its pane, arranged as they were left.

        Coming to a pull request puts its panels back where they were, and the panel in front is
        brought to the front of its place. With nothing on show, the panels are put away.
        """
        shown = self.shown()
        front = self.tab() or FIRST_PANEL
        moving = self.row != self._arranged_for or self.row is None
        # Hiding what holds the keyboard has Qt pass it on as the Tab key would, and a page handed it
        # that way puts it in its first box. ADS hides a panel that goes behind another as a tab, and
        # all of them while it puts an arrangement back; with nothing on show, all of them go. Anything
        # of the panels' that has the keyboard and may be hidden lets go of it first, and what is in
        # front takes it after.
        focused = QApplication.focusWidget()
        handing = (
            focused is not None
            and self.beside.isAncestorOf(focused)
            and (moving or not self.view().isAncestorOf(focused))
        )
        if handing:
            focused.clearFocus()
        self._show_beside()
        self._arranging = True
        self.dock_manager.setUpdatesEnabled(False)          # one change to see, not each step of it
        try:
            if moving:
                kept = self.arrangement_of(self.row) if self.row is not None else ""
                if not (kept and self.dock_manager.restoreState(QByteArray.fromBase64(kept.encode()))):
                    self.dock_manager.restoreState(self._first_arrangement)
                self._place_missing()
                self._arranged_for = self.row
            # An arrangement written down while panels could be turned off can have one closed. It comes
            # back where it was.
            came = [panel for panel in shown if self.docks[panel].isClosed()]
            for panel, dock in self.docks.items():
                if dock.isClosed() == (panel in shown):
                    dock.toggleView(panel in shown)
            self.docks[front].setAsCurrentTab()
            self._fill()
            self._make_room(came)
        finally:
            self.dock_manager.setUpdatesEnabled(True)
            self._arranging = False
            self._note_places()                     # put back, not dropped: ADS does not say it added them
            self._line_dividers()
            self._place_tabs()
        self.reset_tabs.setEnabled(self.row is not None)     # a page that is no pull request's has only GitHub's tab
        if handing:
            self.view().setFocus()

    def _show_beside(self) -> None:
        """Have the panels on show beside the list while something is on show in them, and put away while nothing is.

        With nothing beside it, the list has the window to itself, and so it comes back if it was
        put away. When the panels come again, the divider goes back to where it was.
        """
        wanted = self.current is not None
        if wanted != self.beside.isHidden():
            return                              # already so
        if wanted:
            self.beside.setHidden(False)
            if self._sizes and not self.list.isHidden():
                self._widen_for_panels()
                self.splitter.setSizes(self._sizes)
            return
        if not self.list.isHidden() and self.isVisible():
            self._sizes = self.splitter.sizes()
        self.beside.setHidden(True)
        if self.list.isHidden():
            self.list.setHidden(False)
            self._refresh_list_toggle()

    def _widen_for_panels(self) -> None:
        """Widen the window, the first time the panels come beside the list, to give them the room they last had.

        The list keeps the width it was left at beside the panels, and the panels take what is left
        over. A window that opens narrower than it was when the divider was last placed, put back from
        being maximized, say, or narrowed while the list had it to itself, would leave them a sliver.
        So the first time they come in a run, the window grows to the width the two had together, as
        far as its screen allows: to the right, and to the left as well if there is no more room on
        the right. A window that is maximized or full screen is left as it is, and so is one that is
        wide enough already. After that, the window's size is yours.
        """
        if self._widened or not self.isVisible():
            return
        self._widened = True
        if self.isMaximized() or self.isFullScreen() or not self._sizes:
            return
        short = sum(self._sizes) + self.splitter.handleWidth() - self.splitter.width()
        frame = self.frameGeometry()
        border = frame.width() - self.width()                    # the window manager's frame, if it has one
        room = self.screen().availableGeometry()
        width = min(self.width() + short, room.width() - border)
        if width <= self.width():
            return
        self.resize(width, self.height())
        if frame.left() + width + border > room.right() + 1:
            self.move(max(room.left(), room.right() + 1 - width - border), frame.top())

    def _place_missing(self) -> None:
        """Put back in the window any panel that the arrangement just put back leaves out, as the last tab of GitHub's place.

        An arrangement written down before a panel was added does not have it, and ADS leaves such a panel out of
        the window, to float on its own the moment it is shown.
        """
        home = self.docks[FIRST_PANEL].dockAreaWidget()
        for dock in self.docks.values():
            if dock.dockAreaWidget() is not None:
                continue
            if home is None:
                home = self.dock_manager.addDockWidget(ads.DockWidgetArea.CenterDockWidgetArea, dock)
            else:
                self.dock_manager.addDockWidgetTabToArea(dock, home)

    def _fill(self) -> None:
        """Have each panel hold its pane of what is on show, made now for one you can see that has none yet.

        A panel behind another as a tab waits until it comes to the front, with a blank in its
        place: a Claude panel's page starts a terminal, which is not to be done for one nobody
        looks at.
        """
        made = False
        for panel, dock in self.docks.items():
            if self.row is None:
                view = self.panes.get(OTHER) if panel == FIRST_PANEL and self.current == OTHER else None
            else:
                key = self._pane_of(self.row, panel)[0]
                new = key not in self.panes
                elsewhere = not new and self.panes[key].property("row") != self.row      # a session on two pull requests
                if (new or (elsewhere and key.startswith("claude:"))) and not dock.isClosed() and dock.isCurrentTab():
                    self._open(self.row, panel)
                    made = made or new
                view = self.panes.get(key)
            self.stacks[panel].setCurrentWidget(view or self.blanks[panel])
        if made and self.current in self.panes:
            self.panes[self.current] = self.panes.pop(self.current)      # one made just now is not the one in front

    def _make_room(self, panels: list[str]) -> None:
        """Give each panel just opened a fair share of the room, if it came back to next to none.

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

    def _note_places(self) -> list:
        """The places the panels are in that were not in them when this was last asked: made or moved there by a drag.

        A place is made when a tab is dragged out of its place. One dragged by its strip, or by its
        only tab, is taken out of the panels and put back in elsewhere.
        """
        places = {
            area.property("place"): area
            for area in (self.dock_manager.dockArea(index) for index in range(self.dock_manager.dockAreaCount()))
        }
        arrived = [area for number, area in places.items() if number not in self._places]
        self._places = set(places)
        return arrived

    def _share_room(self, places: list) -> None:
        """Share the room evenly between each place just dropped and the others in its row or column.

        ADS leaves the sharing to Qt, which goes by the sizes the places had last, and a place dropped
        beside another could take nearly all of the room. The place every pull request starts with has
        the size it was given before the window was on show, a fraction of what it has now. ADS's
        EqualSplitOnInsertion does not cover a panel dragged out of its place to one side of it.
        """
        for place in places:
            splitter = place.parentWidget()
            if not isinstance(splitter, QSplitter):
                continue
            showing = [index for index in range(splitter.count()) if not splitter.widget(index).isHidden()]
            if len(showing) < 2:
                continue
            across = splitter.width() if splitter.orientation() == Qt.Orientation.Horizontal else splitter.height()
            share = max((across - splitter.handleWidth() * (len(showing) - 1)) // len(showing), 1)
            sizes = splitter.sizes()
            for index in showing:
                sizes[index] = share
            splitter.setSizes(sizes)

    def _capture(self) -> None:
        """Note how the panels of the pull request on show are arranged, for when it is next shown.

        Tabs of one place with GitHub in front, as every pull request starts, is nothing to note,
        however big that one place happens to be.
        """
        row = self._arranged_for
        if row is None or self._arranging:
            return
        state = self.dock_manager.saveState()
        arrangement = "" if _unsized(state) == self._first else bytes(state.toBase64()).decode()
        if arrangement != self.arrangement_of(row):
            self._set_arrangement(row, arrangement)

    def _dock_moved(self, *_) -> None:
        """A panel was dropped somewhere new, or a divider moved: that is how this pull request is now arranged.

        A place dropped beside others shares the room evenly with them. A panel that comes into view
        by it has its pane made, and the list hears what you can see now.
        """
        self._watch_splitters()
        self._place_tabs()
        arrived = self._note_places()
        if self._arranging:
            return
        self._share_room(arrived)
        self._fill()
        self._capture()
        if self.row is not None and self.visible() != self._told_panels:
            self._tell_list()

    def _tab_choosing(self, area) -> None:
        """A tab is about to come to the front of its place. The keyboard lets go of the one it covers, if it has it.

        A place that has been deleted can still say so as it goes, with nothing left to ask about: see _watch_area.
        """
        if self._arranging or not isValid(area):
            return
        going = area.currentDockWidget()
        # Gone already: the tab in front was dragged out of its place. The one that comes forward in its
        # stead is shown, but it is not the one you are in: the one you dragged is. See _bring_back.
        self._left = area if going is None else None
        focused = QApplication.focusWidget()
        if going is not None and focused is not None and going.isAncestorOf(focused):
            self._keyboard_follows = True
            focused.clearFocus()             # see _arrange: hidden while it held the keyboard, a page would pass it on

    def _tab_chosen(self, area) -> None:
        """A tab came to the front of its place: its pane is the one in front now, and the keyboard goes with it.

        A tab that comes to the front for the first time has its pane made now. When the tab in
        front is dragged away, the one you were in before it comes forward in its place: it is
        shown, and the one dragged stays the one in front.
        """
        follows, self._keyboard_follows = self._keyboard_follows, False
        left, self._left = self._left is area, None
        if MAC and isValid(area):
            self._place_tabs()                      # no line beside the tab in front: see _safari_tabs
        if self._arranging or not isValid(area):
            return
        if left:
            self._bring_back(area)
        dock = area.currentDockWidget()
        panel = dock.property("panel") if dock is not None else None
        if self.row is not None and panel in self.shown():
            key = self._pane_of(self.row, panel)[0]
            fresh = key not in self.panes
            self.stacks[panel].setCurrentWidget(self._open(self.row, panel))
            if key != self.current and not left:
                self.panes[key] = self.panes.pop(key)          # most recently shown goes last
                self.current = key
                self._refresh_bar()
            elif fresh and self.current in self.panes:
                self.panes[self.current] = self.panes.pop(self.current)     # one made just now is not the one in front
            self._tell_list()
            self._capture()
        if follows:
            self.view().setFocus()

    def _bring_back(self, area) -> None:
        """Bring to the front of a place whose tab in front was dragged away the tab you were in most recently of those left.

        ADS brings forward the tab beside the one dragged, whichever that is. A tab is pressed before
        it is dragged, which brings it to the front, so the one you were in before is the one you were
        looking at. Of tabs not yet seen for this pull request, GitHub's comes first, then Claude's,
        as they start. What is brought back is not a tab you chose: the one dragged stays the one you
        are in, and a pane is not made for the tab that was in front only for a moment.
        """
        if self.row is None:
            return
        recent = list(self.panes)                                   # least recently shown first
        order = list(PANELS)

        def last_seen(dock) -> tuple[int, int]:
            panel = dock.property("panel")
            key = self._pane_of(self.row, panel)[0]
            return (recent.index(key) if key in self.panes else -1, -order.index(panel))

        left = [dock for dock in area.openedDockWidgets() if dock.property("panel") in self.shown()]
        wanted = max(left, key=last_seen, default=None)
        if wanted is None or wanted is area.currentDockWidget():
            return
        self._arranging = True
        try:
            wanted.setAsCurrentTab()
        finally:
            self._arranging = False

    def _watch_area(self, area) -> None:
        """Follow a place the panels can be in: which of its tabs is in front, and drags of the whole place by its strip.

        A place the docking library has deleted, such as one emptied by a drag or left behind by another
        pull request's arrangement, can still say its front tab changed after Qt has let go of it. What it
        says then is ignored: asking it anything would fail.
        """
        area.setProperty("place", next(self._place_numbers))
        area.currentChanging.connect(lambda _index, area=area: self._tab_choosing(area))
        area.currentChanged.connect(lambda _index, area=area: self._tab_chosen(area))
        area.titleBar().tabBar().tabMoved.connect(lambda _from, _to: self._place_tabs())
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
        self._line_dividers()

    def _line_dividers(self) -> None:
        """On a Mac, make each divider between places a line, as the one beside the list is (see __init__): those
        made since last time too, as ADS makes them anew when it puts an arrangement back."""
        if MAC:
            for splitter in self.dock_manager.findChildren(ads.CDockSplitter):
                if splitter.handleWidth() != 1:
                    splitter.setHandleWidth(1)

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
            self._note_places()
        self._capture()

    def _set_arrangement(self, row: str, arrangement: str) -> None:
        """Note how a pull request's panels are arranged, so that they come back so: later in this run, or in the next.

        It is written down a moment later, not at every step of a divider being dragged.
        """
        was = self.arrangements.pop(row, "")
        if arrangement:
            self.arrangements[row] = arrangement                      # most recently shown goes last
        for longest_unseen in list(self.arrangements)[: max(len(self.arrangements) - KEPT_LAYOUTS, 0)]:
            del self.arrangements[longest_unseen]
        if was != arrangement:
            self._save_soon.start()

    def _note_left_on(self, row: str, address: str) -> None:
        """Note the page a pull request's GitHub panel has come to, for it to open on again once its pane is gone.

        Its pull request's own page is where a new pane starts, and so it is forgotten there. A page of this app's
        is passed through on the way to GitHub, and a page that is no web page is no place to open on: those are
        not noted. It is written down a moment later, so that it survives the window being killed.
        """
        if not to_reopen(address, self.base):
            return
        was = self.left_on.pop(row, None)
        if address != self.addresses.get(row):
            self.left_on[row] = address                                # most recently shown goes last
        for longest_unseen in list(self.left_on)[: max(len(self.left_on) - KEPT_LAYOUTS, 0)]:
            del self.left_on[longest_unseen]
        if was != self.left_on.get(row):
            self._save_soon.start()

    def reset_arrangement(self) -> None:
        """Put the panels of the pull request on show back as every pull request starts, as the strip's button asks.

        They become tabs of one place again, in order, with GitHub in front, however they had been
        arranged; that arrangement is forgotten, for this run and the next. Each panel's page is kept
        as it was. The keyboard, if it was in a panel that goes behind another, goes to GitHub's.
        """
        if self.row is None:
            return
        self._set_arrangement(self.row, "")
        # Put back the arrangement it now has, the first, rather than note the one on show as its own.
        self._arranged_for = None
        self.show_row(self.row, FIRST_PANEL)

    def put_panels_away(self) -> None:
        """Put the panels away and give the list the whole window, as the strip's close button and Ctrl+W ask.

        Nothing is closed: the panes of what was on show are kept, as when another row is chosen,
        and choosing its row again brings it back with its panels arranged and its pages as they
        were left. The list comes back if it was put away. The keyboard, if it was in a panel, goes
        to the list. The divider goes back to where it was when the panels next come.
        """
        if self.current is None:
            return
        self._capture()                                    # how its panels are arranged, for when they come back
        self.current = self.row = None
        self._show_status(None)
        self._arrange()
        self._refresh_bar()
        self._tell_list()

    def toggle_list(self, on: bool) -> None:
        """Put the list away, to give the panels its room, or bring it back.

        Not while nothing is beside it: the window would be empty.
        """
        if self.list.isHidden() != on or (not on and self.beside.isHidden()):
            self._refresh_list_toggle()          # already so, or not to be: the button says how it is
            return
        if not on:
            self._sizes = self.splitter.sizes()
            if self._has_keyboard(self.list):
                self.view().setFocus()
        self.list.setHidden(not on)
        if on and self._sizes:
            self.splitter.setSizes(self._sizes)
        self._refresh_list_toggle()

    def _refresh_list_toggle(self) -> None:
        """Have the list's button show whether the list is on show, and say what it will do: hide it, or show it."""
        shown = not self.list.isHidden()
        self.list_toggle.setChecked(shown)
        tip = f"{'Hide' if shown else 'Show'} the list ({key_names(self.list_key.shortcuts())})"
        self.list_toggle.setToolTip(tip)
        self.list_toggle.setStatusTip(tip)
        self.list_key.setText("Hide List" if shown else "Show List")        # as a Mac's View menu says it

    def learn(self, row: str, session: str) -> None:
        """Take a page's word for which review a pull request has, or that it has none.

        What its Claude panel shows follows this: the review's terminal, or the offer to start
        one. A review whose terminal is open here is left where it is whatever is said: a newer
        review may have taken its place on the row, but this is the one you are in the middle of.
        A session that the pull request's Claude panel said was taken off it is not brought back:
        the list has not caught up yet. Only a panel that starts or connects it again does that.
        """
        session = session if SESSION_ID.fullmatch(session or "") else ""
        if session and self.taken_off.get(row) == session:
            return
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
        if url.path == LINK_PATH:
            if asker is not None:
                self.follow_link(row, asked.get("url", ""))
        elif url.path == BAR_PATH:
            if asker is None:
                self._list_bar_said(asked.get("said"))      # only the list's own bar counts
        elif url.path == CHANGED_PATH:
            self._pass_on(asker)
        elif url.path == BROWSER_PATH:
            self.open_in_browser(asked.get("url", ""))
        elif not row:
            return
        elif url.path == TABS_PATH:
            self.learn(row, asked.get("session", ""))
        elif url.path == ROW_PATH:
            panel = asked.get("tab") or None
            session = asked.get("session")
            news = False
            gone = None
            if panel == "claude" and session and SESSION_ID.fullmatch(session):
                news = self.review.get(row) != session
                self.review[row] = session        # a review asked for by name is the one to show
                self.taken_off.pop(row, None)
            elif panel == "claude" and session == "":
                gone = self.review.pop(row, None)   # none to show, said by one that knows: the offer to start one
                news = gone is not None
                if gone:
                    self.taken_off[row] = gone
            elif session is not None:
                self.learn(row, session)
            github = asked.get("github", "")
            if asked.get("exact") != "1" and pull_request_at(github) is not None:
                self.addresses[row] = github               # where the row says it is: its GitHub panel starts there
            self.show_row(
                row, panel, address=github if may_show(github, self.base) else None, exact=asked.get("exact") == "1"
            )
            if gone:
                self._drop_session_pane(row, gone)
            if news and asker is not None:
                self._pass_on(asker)              # a review started, or a session connected, from a pane: the list should know

    def open_in_browser(self, address: str) -> None:
        """Open a page in your usual browser, as the list of mentions asks for one not on your list.

        Only GitHub, or this app (which sends a masked one on to GitHub), is opened: a page cannot have this
        window hand anything else to the desktop.
        """
        if may_show(address[:8000], self.base):
            QDesktopServices.openUrl(QUrl(address[:8000]))

    def _drop_session_pane(self, row: str, session: str) -> None:
        """Close the pane of a session that a pull request's Claude panel showed, now that the pull request has none.

        It was taken off the pull request's list: the panel offers to start or connect one instead, as it did at
        first, and nothing of the session is kept behind it. A pane that has moved on to another pull request that
        has the session is that one's, and is left alone.
        """
        key = f"claude:{session}"
        view = self.panes.get(key)
        if view is None or view.property("row") != row or key == self.current:
            return
        typing_there = self._has_keyboard(view)
        del self.panes[key]
        self._discard(view, typing_there)
        self._tell_list()                         # its terminal is no longer open here

    def follow_link(self, row: str, address: str) -> None:
        """Follow a link clicked in a pull request's Claude terminal.

        A link to the pull request on GitHub, or to any page of it (its files, its commits, one
        comment), goes to its GitHub panel, which comes to the front. Anything else opens in your
        usual browser: the panels are this pull request's, and another page would take its GitHub
        panel from it. Only web addresses are followed. Where the pull request is comes from the
        server; if it has not said yet, it is asked, and the link is followed once it answers.
        """
        target = QUrl(address[:8000])
        if not target.isValid() or target.scheme() not in ("http", "https") or not target.host():
            return
        if row and row not in self.addresses:
            request = QNetworkRequest(QUrl(f"{self.base}/pr/{quote(row, safe='')}/status"))
            request.setTransferTimeout(5_000)
            reply = self.network.get(request)
            reply.finished.connect(lambda: self._address_came(reply, row, target))
            return
        self._follow(row, target)

    def _address_came(self, reply: QNetworkReply, row: str, target: QUrl) -> None:
        """Note where a pull request is, as the server said, and follow the link that was waiting on it.

        Should the server not say, the link is taken for one to somewhere else, and opens in your browser.
        """
        reply.deleteLater()
        status = None
        if reply.error() == QNetworkReply.NetworkError.NoError:
            try:
                status = json.loads(bytes(reply.readAll().data()).decode("utf-8"))
            except ValueError:
                status = None
        if isinstance(status, dict) and isinstance(status.get("github"), str):
            self.addresses[row] = status["github"]
        self._follow(row, target)

    def _follow(self, row: str, target: QUrl) -> None:
        address = target.toString()
        pull = self.addresses.get(row, "")
        if row and pull and of_pull_request(address, pull):
            self.show_row(row, FIRST_PANEL, address=address, exact=True)
        else:
            QDesktopServices.openUrl(target)

    def _has_keyboard(self, view: QWidget) -> bool:
        """Say whether a widget, or something inside it such as a page, is where typing goes at the moment."""
        focused = QApplication.focusWidget()
        return focused is not None and (focused is view or view.isAncestorOf(focused))

    def follow_pointer(self, view: QWebEngineView) -> None:
        """The pointer has come into a page, with focus_follows_mouse on: the keyboard goes there.

        Only from one page to another. A box you are typing in, the address or a find, keeps the keyboard until you
        click elsewhere. Nothing moves while a button is held, which is a drag of a panel or a divider, while a menu
        is open, or while another window is in front.
        """
        if not view.isVisible() or not self.isAncestorOf(view) or self._has_keyboard(view):
            return
        if QApplication.activeWindow() is not self or QApplication.activePopupWidget() is not None:
            return
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return
        focused = QApplication.focusWidget()
        while focused is not None and not isinstance(focused, QWebEngineView):
            focused = focused.parentWidget()
        if QApplication.focusWidget() is not None and focused is None:
            return
        view.setFocus(Qt.FocusReason.MouseFocusReason)

    def _discard(self, view: QWebEngineView, typing_there: bool = False) -> None:
        """Take a pane that is no longer kept out of the window and destroy it.

        `typing_there` says the keyboard was in it. Left to itself, Qt passes the keyboard on
        from a view that goes away as the Tab key would, and a page handed it that way puts
        it in its first box: the list's search, as like as not. It goes to what is now in front.
        """
        if typing_there:
            self.view().setFocus()
        self.stacks[view.property("panel")].removeWidget(view)
        if view.property("side") != "notes":
            _discard(view)
            return
        # Notes are saved a moment after you stop typing. What has not been saved yet is saved now, and then the
        # pane goes; if its page does not answer, it goes a little later all the same.
        self._going[id(view)] = view

        def gone(_saved=None) -> None:
            if self._going.pop(id(view), None) is not None:
                _discard(view)

        view.page().runJavaScript(FLUSH, gone)
        QTimer.singleShot(FLUSH_WAIT, gone)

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
        """Let the list mark the pull request on show and the panels of it you can see, and those with panes kept open behind it."""
        self._told_panels = self.visible() if self.row is not None else []
        state = {
            "row": self.row,
            "tab": self.tab(),
            "panels": self._told_panels,
            "rows": sorted({view.property("row") for view in self.panes.values() if view.property("row")}),
            "terminals": sorted(key.removeprefix("claude:") for key in self.panes if key.startswith("claude:")),
            "review": self.review.get(self.row) if self.row else None,
        }
        self.list.page().runJavaScript(f"window.reviewDocketPanes && window.reviewDocketPanes({json.dumps(state)})")
        self._mark_claude()                       # whether the Claude panel is in view changes whether its tab pulses

    def heard_change(self, address: str) -> None:
        """Note that a GitHub panel's page, at `address`, has sent GitHub a change, to have its pull request fetched again.

        Not at once: GitHub takes a moment over a change, and one thing you do can send several, such as a
        review and its comments, or a merge and then deleting its branch. So it waits until the panels have
        sent nothing for a moment, though for no more than a while however busy they keep. Pages that are
        not of a pull request change nothing on your list.
        """
        pull = pull_request_at(address)
        if pull is None:
            return
        now = time.monotonic()
        if not self._changed:
            self._changes_began = now
        self._changed.add(pull)
        if (now - self._changes_began) * 1000 < CHANGES_WAIT_AT_MOST - CHANGES_SETTLE or not self._changes_settle.isActive():
            self._changes_settle.start()          # from now

    def _fetch_changed(self) -> None:
        """Have the server fetch again each pull request a GitHub panel has changed. It answers in _fetched."""
        changed, self._changed = self._changed, set()
        for repo, number in sorted(changed):
            request = QNetworkRequest(QUrl(f"{self.base}/refresh"))
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/x-www-form-urlencoded")
            request.setTransferTimeout(REFRESH_TIMEOUT)
            reply = self.network.post(request, QByteArray(urlencode({"repo": repo, "number": number}).encode()))
            reply.finished.connect(lambda reply=reply: self._fetched(reply))

    def _fetched(self, reply: QNetworkReply) -> None:
        """Have the pages look again if the server says fetching a pull request changed what they show.

        One not on your list, or one GitHub would not give, changes nothing here: the next sync sees to it.
        """
        reply.deleteLater()
        if reply.error() != QNetworkReply.NetworkError.NoError:
            return
        try:
            said = json.loads(bytes(reply.readAll().data()).decode("utf-8"))
        except ValueError:
            return
        if isinstance(said, dict) and said.get("changed") is True:
            self._job_ended()

    def _job_ended(self) -> None:
        """Have the list and the details look now for a job that has just ended on the server, and the strip ask again.

        Each redraws only if the job changed what it shows, and then no more when its own next look finds the job.
        """
        script = "window.reviewDocketJobEnded && window.reviewDocketJobEnded()"
        self.list.page().runJavaScript(script)
        for view in self.panes.values():
            if view.property("side") == "details":       # the details, and Claude panels with no review
                view.page().runJavaScript(script)
        self._ask_status()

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
        scheme = "dark" if _is_dark() else "light"
        terminal = scheme if self.terminal_theme == "auto" else self.terminal_theme
        blank = TERMINAL_BLANK[terminal] if side == "claude" else BLANK[side][scheme]
        view.page().setBackgroundColor(QColor(blank))

    def _scheme_changed(self, _scheme) -> None:
        """Tint the window and its pages again once the desktop has gone from light to dark, or back: see __init__."""
        self._retint.start()

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt's naming)
        """Tint the window and its pages again when the desktop gives it other colors: see __init__."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "_retint"):     # not while it is being made
            self._retint.start()

    def _tint_all(self) -> None:
        """Have the window and its pages follow the desktop from light to dark, or back.

        The pages are told as well. On Linux, Qt WebEngine gives an open page the desktop's setting
        only when the page's settings change: otherwise a page stays as it was until it is loaded
        again, which would lose your place, and anything half typed. Setting one of the profile's
        settings counts, even to what it already is, and every page then hears that the desktop has
        changed, just as in a browser.
        """
        if self._released:
            return
        settings = self.profile.settings()
        nudge = QWebEngineSettings.WebAttribute.ShowScrollBars
        settings.setAttribute(nudge, settings.testAttribute(nudge))
        for view in (self.list, *self.panes.values()):
            self._tint(view, view.property("side"))
        self._style_browsing()
        self._style_strip()                         # the list's page says its own new colours when it changes
        # ADS loads its style sheet anew when the desktop goes from light to dark, and perhaps only once
        # this has run: lay this window's additions over it after that.
        QTimer.singleShot(0, self._style_docks)

    def _style_strip(self) -> None:
        """The strip is the colour of the list's page, with its words' colour and the line under it that its
        top bar has, so the two read as one band across the window, whatever the desktop's own colours. Its
        buttons are pictures on the strip itself, as the list's bar's are on the bar, with a rounded square
        behind one only while the pointer is on it, and a darker one while it is pressed. The list's button is
        a switch, but one that needs no look of its own for being on: whether the list is on show is there to
        see beside it. The times are a step quieter than the words before them, as on the row."""
        bar = self._list_bar
        around = bar["background"] if bar else QApplication.palette().color(QPalette.ColorRole.Window)
        words = bar["ink"] if bar and bar["ink"] else QApplication.palette().color(QPalette.ColorRole.WindowText)
        dark = around.lightness() < 128
        self.strip.setStyleSheet(
            f"#strip {{ background: {bar['background'].name()}; border-bottom: 1px solid {bar['rule'].name()}; }}" if bar else ""
        )
        on, over = (around.lighter(170), around.lighter(135)) if dark else (around.darker(115), around.darker(106))
        button = (
            "QToolButton { padding: 4px 6px; margin: 3px 2px; border: 0; border-radius: 4px; background: transparent; }"
            f"QToolButton:hover {{ background: {over.name()}; }}"
            f"QToolButton:pressed {{ background: {on.name()}; }}"
        )
        self.list_toggle.setStyleSheet(button)
        self.list_toggle.setIcon(_symbols({"list": _sidebar(words)})["list"])
        self.reset_tabs.setStyleSheet(button)
        self.reset_tabs.setIcon(_tabs_reset(words))
        self.close_panels.setStyleSheet(button)
        self.close_panels.setIcon(_symbols({"closer": _cross(words)})["closer"])
        self.reason.setStyleSheet(f"color: {words.name()};")
        self.times.setStyleSheet(f"color: rgba({words.red()}, {words.green()}, {words.blue()}, 0.7);")
        quiet = QColor(words)
        quiet.setAlphaF(0.7)
        self._draw_watching(quiet)
        if MAC and bar:
            self._title_band = bar["background"]
            handle = self.windowHandle()
            self.update(0, 0, self.width(), handle.safeAreaMargins().top() if handle else 0)      # the band alone

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt's naming)
        """On a Mac, the band behind the title bar: see __init__."""
        super().paintEvent(event)
        top = self.windowHandle().safeAreaMargins().top() if self._title_band is not None and self.windowHandle() else 0
        if top > 0:
            painter = QPainter(self)
            painter.fillRect(QRect(0, 0, self.width(), top), self._title_band)
            painter.end()

    def _draw_watching(self, colour: QColor) -> None:
        """The binoculars for a pull request you only watch: 16 pixels beside words of 14, as on the list's row,
        and as much bigger as the list's zoom makes the strip's words."""
        pixels = self.reason.font().pixelSize()
        side = round(pixels * 16 / 14) if pixels > 0 else 16
        self.watching.setPixmap(_binoculars(colour).pixmap(QSize(side, side), self.devicePixelRatioF()))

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
        font = bar.get("font")
        font = font if isinstance(font, (int, float)) and not isinstance(font, bool) and 4 <= font <= 200 else None
        self._list_bar = {
            "height": height, "background": background, "rule": rule or background, "ink": _css_colour(bar.get("ink")), "font": font,
        }
        self._fit_strip()

    def _fit_strip(self) -> None:
        """Make the strip as tall on the screen as the list's top bar is, its words as big as the bar's, and its
        colours the list's.

        The page measures its bar and its words in its own pixels, which the list's zoom makes bigger or
        smaller on the screen. Its buttons are sized to the height it is given, so they fit it however small.
        A page that did not say how big its words are leaves the strip's at the desktop's own size.
        """
        if self._list_bar is None:
            return
        height = max(round(self._list_bar["height"] * self.zoom["list"]), STRIP_LEAST)
        self.strip.setFixedHeight(height)
        if self._list_bar["font"]:
            pixels = max(round(self._list_bar["font"] * self.zoom["list"]), 6)
            for label in (self.reason, self.times):
                font = label.font()               # the reason keeps its bold
                font.setPixelSize(pixels)
                label.setFont(font)
        picture = max(12, min(round(height * 0.36), 26))
        for button in (self.list_toggle, self.reset_tabs, self.close_panels):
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
        if isinstance(status.get("github"), str):
            self.addresses[row] = status["github"]       # for telling a link to it from any other
        if isinstance(status.get("review"), str):
            self.learn(row, status["review"])

    def _show_status(self, status: dict | None) -> None:
        """Say in the strip where the pull request on show stands, and for how long, in words. Nothing while unknown."""
        def said(name: str) -> str:
            value = (status or {}).get(name)
            return value if isinstance(value, str) else ""

        self.status = {name: said(name) for name in ("reason", "said", "watching")} if status else None
        self.reason.setText(said("reason"))
        self.times.setText(said("said"))
        watching = said("watching")
        self.watching.setVisible(bool(watching))
        self.watching.setToolTip(f"Watching. {watching}" if watching else "")
        claude = (status or {}).get("claude")
        self.claude = (
            {name: claude.get(name) if isinstance(claude.get(name), str) else "" for name in ("kind", "label", "sentence")}
            if isinstance(claude, dict) else None
        )
        self._mark_claude()

    def _mark_claude(self) -> None:
        """Mark the Claude tab with what the session on the row of the pull request on show is doing, and say it
        in the row's words when the pointer rests on the tab.

        A session at work pulses only while the Claude panel is out of sight: in view, its terminal shows as
        much itself. Any other mark stays in view as well. One that waits on you goes once you have looked at
        the session, as the row's does.
        """
        claude = self.claude or {}
        marked = MARKS.get(claude.get("kind", ""))
        if marked == "busy" and "claude" in self.visible():
            marked = None
        if marked != "busy":
            self._pulse.stop()
        elif marked != self._marked:
            self._pulse_step = 0
            self._pulse.start()
        self._marked = marked
        self._draw_mark()
        label, sentence = claude.get("label", ""), claude.get("sentence", "")
        joined = " " if label.endswith(("?", "!", ".")) else ". "
        self.docks["claude"].setTabToolTip(joined.join(filter(None, (label, sentence))))

    def _draw_mark(self) -> None:
        """Give the Claude tab its mark as it is now, at this step of its pulse if it has one.

        The mark is drawn at the right of a square as big as a tab's icon, next to the name. While it has one, the
        tab gives up as much of its padding as is empty to the left of the mark, so the mark starts where the other
        tabs' names do. With none, the tab has no icon and its full padding, as the other tabs do: an empty square
        there looked like a name out of line. The tab is narrower then, so the tabs after it move over as a mark
        comes and goes.

        The padding is the tab's own style sheet, not a rule on a property in the dock manager's: polishing the tab
        again once the property changes leaves its padding as it was, while a style sheet of its own lays it out anew.
        """
        dock = self.docks["claude"]
        sheet = ""
        if self._marked is None:
            dock.setIcon(QIcon())
        else:
            words = QApplication.palette().color(QPalette.ColorRole.WindowText)
            words.setAlphaF(BEHIND)                   # as the name of a tab behind another: a pulse is only ever on one
            strength = 1.0
            if self._marked == "busy":
                strength = 0.625 + 0.375 * math.cos(2 * math.pi * self._pulse_step / PULSE_STEPS)
            dock.setIcon(_mark(self._marked, words, _is_dark(), strength, self._mark_colours))
            icon = QApplication.style().pixelMetric(QStyle.PixelMetric.PM_SmallIconSize)
            if not MAC:                               # a Mac's tabs share their bar evenly, their names in the middle
                sheet = f"ads--CDockWidgetTab {{ padding-left: {max(TAB_PADDING - round(icon * (1 - MARK_SHARE)), 0)}px; }}"
        tab = dock.tabWidget()
        if tab.styleSheet() != sheet:                 # only as the mark comes or goes, not at every step of a pulse
            tab.setStyleSheet(sheet)

    def _step_pulse(self) -> None:
        self._pulse_step = (self._pulse_step + 1) % PULSE_STEPS
        self._draw_mark()

    def _ask_sessions(self) -> None:
        """Ask the server whether any Claude session has changed. The answer comes to _sessions_came."""
        request = QNetworkRequest(QUrl(f"{self.base}/sessions/status"))
        request.setTransferTimeout(10_000)
        reply = self.network.get(request)
        reply.finished.connect(lambda: self._sessions_came(reply))

    def _sessions_came(self, reply: QNetworkReply) -> None:
        """Have the strip ask again where the pull request on show stands if a session has changed since last time:
        the mark on its Claude tab may say something else now. Then ask again later, sooner while a session is at
        work. A server that cannot say is asked again in a while."""
        reply.deleteLater()
        if self._released:
            return
        moving = False
        said = None
        if reply.error() == QNetworkReply.NetworkError.NoError:
            try:
                said = json.loads(bytes(reply.readAll().data()).decode("utf-8"))
            except ValueError:
                said = None
        if isinstance(said, dict) and isinstance(said.get("version"), str):
            moving = said.get("moving") is True
            if self._sessions_seen is not None and said["version"] != self._sessions_seen and self.row is not None:
                self._ask_status()
            self._sessions_seen = said["version"]
        self._sessions_soon.start(SESSIONS_EVERY[moving])

    def _loading(self, view: QWebEngineView, percent: int) -> None:
        """Note how far a pane has got with loading, and show it if that pane is the one in the GitHub panel."""
        view.setProperty("loading", percent)
        if view is self.github_view():
            self._show_progress()

    def _show_progress(self) -> None:
        view = self.github_view()
        percent = view.property("loading") if view is not None else None
        self.progress.setValue(percent if isinstance(percent, int) and 0 < percent < 100 else 0)

    # -------------------------------------------------------------- zoom

    def _keep_zoom(self, view: QWebEngineView, side: str) -> None:
        """Give a view its side's remembered zoom, keep it there, and notice when you change it."""
        view.setZoomFactor(self.zoom[side])
        # A page can come up at its own size again after loading. Put ours back if it has.
        view.loadFinished.connect(lambda _ok, view=view, side=side: self._apply_zoom(view, side))
        view.page().zoomFactorChanged.connect(lambda factor, view=view, side=side: self._noticed_zoom(view, side, factor))
        self.pinches.watch(view)

    def _apply_zoom(self, view: QWebEngineView, side: str) -> None:
        """Bring one view to its side's zoom, if it is not there already."""
        if abs(view.zoomFactor() - self.zoom[side]) > 0.004:
            self._zooming = True
            try:
                view.setZoomFactor(self.zoom[side])
            finally:
                self._zooming = False

    def _noticed_zoom(self, view: QWebEngineView, side: str, factor: float) -> None:
        """A view's zoom changed without the keys below or a pinch: Ctrl and the wheel."""
        if self._zooming or view.page().isLoading():
            return        # our own doing, or a page settling as it loads: not a choice of yours
        self._set_zoom(side, factor)

    def swiped(self, view: QWebEngineView, angle: float) -> None:
        """Go back in a GitHub pane swiped to the right, and forward in one swiped to the left, as Safari does.

        Only a GitHub pane goes anywhere: this app's own pages have nothing to go back to. See Pinches.
        """
        if view.property("side") != "github":
            return
        if round(angle) % 360 == 0:
            view.back()
        elif round(angle) % 360 == 180:
            view.forward()

    def pinch(self, view: QWebEngineView, change: float) -> None:
        """Zoom the kind of view a pinch is over by one step of the pinch: `change` is how much bigger, 0.1 for a tenth.

        A pinch comes as many small steps, each too small to change a zoom kept to hundredths. What it
        has come to is kept unrounded, and carried on from while the zoom is still what it made it.
        """
        side = view.property("side")
        if side not in self.zoom:
            return
        start = self.zoom[side]
        if self._pinched is not None and abs(_a_zoom(self._pinched) - start) < 0.004:
            start = self._pinched
        self._pinched = min(max(start * (1 + change), ZOOM_STEPS[0]), ZOOM_STEPS[-1])
        self._set_zoom(side, self._pinched, soon=True)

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

    def _set_zoom(self, side: str, factor: float, *, soon: bool = False) -> None:
        """Make `factor` the zoom of a whole side, remember it, and say what it now is.

        With `soon`, for the many steps of a pinch, it is written down a moment after the last of them.
        """
        factor = _a_zoom(factor)
        changed = abs(factor - self.zoom[side]) > 0.004
        self.zoom[side] = factor
        for view in (self.list, *self.panes.values()):
            if view.property("side") == side:
                self._apply_zoom(view, side)
        if changed:
            if soon:
                self._save_soon.start()
            else:
                self._save_state(layout=False)
            QToolTip.showText(QCursor.pos(), f"{SIDES[side]}: {round(factor * 100)}%", self, QRect(), 1500)
        if side == "list":
            self._fit_strip()                       # the list's bar is bigger or smaller on the screen now: so is the strip

    # ------------------------------------------------ beside the list

    def _beside(self) -> QWidget:
        """Everything beside the list: a strip over the panels, which are ADS tabs.

        The strip has the list's button, then where the pull request on show stands and for how
        long, as its row in the list says them, then a button that puts its panels back as they
        started, and at the far end one that puts the panels away.
        """
        strip = self.strip = QWidget()
        strip.setObjectName("strip")
        strip.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(strip)
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(0)

        # The list's own button: a picture of a window with its side pane, the way a sidebar is shown and
        # hidden elsewhere on the desktop, with F9, GNOME's key for it (⌃⌘S on a Mac, Finder's). It is for the whole
        # window, not one pull request, and so it is at the very start of the strip, ahead of everything about the pull
        # request on show. The keyboard stays where it was when it is used.
        self.list_toggle = QToolButton()
        self.list_toggle.setCheckable(True)
        self.list_toggle.setChecked(True)
        self.list_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_toggle.setAutoRaise(True)
        self.list_toggle.setIconSize(QSize(18, 18))
        self.list_toggle.setAccessibleName("List")
        self.list_toggle.toggled.connect(self.toggle_list)
        row.addWidget(self.list_toggle)
        self.list_key = self._command("Hide List", self.list_toggle.click, "list")
        row.addSpacing(10)

        # Where the pull request on show stands, in bold, then how long it has waited and since anyone acted, in
        # words: what its row in the list says, so the strip says it with the list put away. Squeezed, the first is
        # cut short before the second.
        # Binoculars before it for a pull request you only watch, as before the row's sentence in the list.
        self.watching = QLabel()
        self.watching.setContentsMargins(0, 0, 6, 0)
        self.watching.hide()
        row.addWidget(self.watching)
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

        # A way back to the panels as every pull request starts: tabs of one place, in order, GitHub in front.
        # A picture of those tabs with an arrow going back round, so that it is not taken for the GitHub
        # panel's reload just below. It is for the pull request on show, and the keyboard stays where it was.
        self.reset_tabs = QToolButton()
        self.reset_tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.reset_tabs.setAutoRaise(True)
        self.reset_tabs.setIconSize(QSize(18, 18))
        self.reset_tabs.setAccessibleName("Reset tabs")
        self.reset_tabs.setToolTip(
            "Reset tabs: put this pull request's GitHub, Claude, Details and Notes back as tabs of one place, GitHub in front"
        )
        self.reset_tabs.setStatusTip(self.reset_tabs.toolTip())
        self.reset_tabs.clicked.connect(self.reset_arrangement)
        row.addWidget(self.reset_tabs)

        # At the very end, where a panel's own close button is: a cross, that puts the panels away and gives the list
        # the whole window, as Ctrl+W does. Nothing of the pull request's is closed: its row brings it back as it was
        # left. It is for the panels as a whole, not one pull request, and the keyboard stays where it was, unless that
        # was in the panels.
        self.close_panels = QToolButton()
        self.close_panels.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_panels.setAutoRaise(True)
        self.close_panels.setIconSize(QSize(18, 18))
        self.close_panels.setAccessibleName("Close panels")
        self.close_panels.setToolTip(
            f"Close panels ({key_names(keys_for('close'))}): give the list the whole window."
            " The pull request is kept as it is, to come back to from its row"
        )
        self.close_panels.setStatusTip(self.close_panels.toolTip())
        self.close_panels.clicked.connect(self.put_panels_away)
        row.addWidget(self.close_panels)
        self._style_strip()

        # The panels are tabs of ADS's, in a dock manager of their own, so that arranging them cannot move
        # the list. Its settings are for the whole program, and must be set before it is made.
        flag = ads.CDockManager.eConfigFlag
        ads.CDockManager.setConfigFlags(
            flag.AlwaysShowTabs                    # a panel alone in its place still has a tab to drag it by
            | flag.EqualSplitOnInsertion           # a panel dropped beside another shares the room evenly with it
            | flag.OpaqueSplitterResize            # the pages follow a divider as it moves
            | flag.DragPreviewShowsContentPixmap   # what is being dragged looks like what it is
            | flag.XmlCompressionEnabled           # a pull request's arrangement is then a few hundred bytes
        )   # and nothing else: no close button on a tab, no buttons on a place for floating or closing it, nor any
            # double click that floats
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
            dock.setFeatures(MOVABLE)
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
        # Tabs of one place, in order, GitHub in front: where every pull request starts.
        self._first_arrangement = self.dock_manager.saveState()
        self._first = _unsized(self._first_arrangement)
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

        Each tab is taller, its name larger and a little heavier, with as much room after it as
        before it, up to the line at the tab's end as from the line at the end of the one before.
        ADS's own layout leaves more room after a name than before it (see _room_around_name),
        so the padding after is that much less than the padding before. The one in front stands
        a step apart from the strip it is in and is underlined in the theme's highlight, as the
        switches once were. ADS dims the names behind it to the theme's "light" colour, which in
        a dark theme is all but the background; here they are the words' own colour, a little
        faded. This is laid over ADS's style sheet, and laid over again whenever ADS loads it anew.

        The Claude tab's mark is drawn again here, in the new colors: see _draw_mark.
        """
        own = self.dock_manager.styleSheet().split(OWN_STYLE)[0]
        if MAC:
            self.dock_manager.setStyleSheet(own + OWN_STYLE + self._safari_tabs() + self._mac_panels())
            self._place_tabs()
            self._draw_mark()
            return
        palette = QApplication.palette()
        words = palette.color(QPalette.ColorRole.WindowText)
        around = palette.color(QPalette.ColorRole.Window)
        front = around.lighter(135) if around.lightness() < 128 else around.darker(106)
        size = round(QApplication.font().pointSizeF() * 1.12, 1)
        before, after = _room_around_name(self.docks[FIRST_PANEL].tabWidget())       # one that never has an icon
        self.dock_manager.setStyleSheet(
            own
            + OWN_STYLE
            + f"ads--CDockWidgetTab {{ min-height: 30px; padding: 0 {max(TAB_PADDING + before - after, 0)}px 0 {TAB_PADDING}px;"
            " border-style: solid; border-color: palette(dark); border-width: 0 1px 2px 0; border-bottom-color: transparent; }"
            + f' ads--CDockWidgetTab[activeTab="true"] {{ background: {front.name()}; border-bottom-color: {self._highlight}; }}'
            # No padding on the name itself: ADS sizes it by its words alone, and padding would cut them off.
            + f" ads--CDockWidgetTab QLabel {{ font-size: {size}pt; font-weight: 600;"
            f" color: rgba({words.red()}, {words.green()}, {words.blue()}, {BEHIND}); }}"
            + ' ads--CDockWidgetTab[activeTab="true"] QLabel { color: palette(window-text); }'
        )
        self._draw_mark()

    def _safari_tabs(self) -> str:
        """On a Mac, each place's tabs as Safari draws its own, in a bar of their own a step darker than the window.

        The tabs are ADS's, not a tab bar of Qt's, since they are what a panel is dragged by; so they are drawn to
        look like Safari's. They share the bar's width evenly (see _place_tabs), each name in the middle of its tab
        in the desktop's own type. The tab in front is a rounded pill a step lighter than the bar, its name in the
        words' own colour; the others are only their names, a little fainter, with a hairline between each and the
        next, and a pill of their own, fainter still, under the pointer. There is no line beside the tab in front,
        nor after the last: which tabs those are is said by _place_tabs. Only colours follow from that, never
        sizes: polishing a tab again once it changes would leave its size as it was.
        """
        palette = QApplication.palette()
        around = palette.color(QPalette.ColorRole.Window)
        words = palette.color(QPalette.ColorRole.WindowText)
        dark = _is_dark()
        bar = around.darker(125) if dark else around.darker(108)
        front = around.lighter(140) if dark else _blend(around, QColor("white"), 0.85)
        over = _blend(bar, front, 0.5)
        divider = _blend(bar, words, 0.2)
        font = QApplication.font()
        return (
            f"ads--CDockAreaTitleBar {{ background: {bar.name()}; padding: 0 {SAFARI_TAB_GAP * 2}px; }}"
            f" ads--CDockWidgetTab {{ min-height: {SAFARI_TAB_HEIGHT}px; margin: 4px {SAFARI_TAB_GAP}px; padding: 0 10px;"
            f" background: transparent; border: 0; border-right: 1px solid {divider.name()}; border-radius: 0; }}"
            ' ads--CDockWidgetTab[divided="false"] { border-right-color: transparent; }'
            f" ads--CDockWidgetTab:hover {{ background: {over.name()}; border-right-color: transparent;"
            f" border-radius: {SAFARI_ROUNDING}px; }}"
            f' ads--CDockWidgetTab[activeTab="true"] {{ background: {front.name()}; border-right-color: transparent;'
            f" border-radius: {SAFARI_ROUNDING}px; }}"
            f" ads--CDockWidgetTab QLabel {{ font-size: {font.pointSizeF()}pt; font-weight: normal;"
            f" color: rgba({words.red()}, {words.green()}, {words.blue()}, {BEHIND}); }}"
            f' ads--CDockWidgetTab[activeTab="true"] QLabel {{ color: {words.name()}; }}'
        )

    def _mac_panels(self) -> str:
        """On a Mac, each panel behind its tabs with the window's colour, and a hairline above it.

        ADS colours both with the theme's "dark", which a Mac has as a light grey whether the desktop is light or dark:
        a band of it showed wherever a panel showed through, such as between the GitHub panel's strip and its page.
        """
        window = QApplication.palette().color(QPalette.ColorRole.Window)
        return f" ads--CDockWidget {{ background: {window.name()}; border-color: {_hairline().name()}; }}"

    def _place_tabs(self) -> None:
        """On a Mac, have each place's tabs share the width of its bar evenly, as Safari's do, and tell each whether a line
        follows it: not the tab in front, nor the one before it, nor the last (see _safari_tabs). Done again whenever tabs
        move, come or go, or another comes to the front, since ADS lays a place's bar out anew when it puts an arrangement
        back.

        ADS keeps its tabs to the left of their bar, with room after them: here the tabs, not the room, are given the
        width.
        """
        if not MAC:
            return
        for area in self.dock_manager.findChildren(ads.CDockAreaWidget):
            title = area.titleBar()
            bar = title.tabBar()
            if bar.sizePolicy().horizontalPolicy() != QSizePolicy.Policy.Expanding:
                bar.setSizePolicy(QSizePolicy.Policy.Expanding, bar.sizePolicy().verticalPolicy())
            row = title.layout()
            if row.stretch(row.indexOf(bar)) != 1:
                row.setStretch(row.indexOf(bar), 1)
            # The tabs, not the room after them. By index and by tab, never by the layout's own items: they are not Qt
            # objects, so Qt cannot say when ADS deletes one, and a Python object kept for one could later stand for
            # whatever else is made where it was.
            inner = bar.widget().layout()
            every = [bar.tab(index) for index in range(bar.count())]
            of_tabs = {inner.indexOf(tab) for tab in every}
            for index in range(inner.count()):
                wanted = 1 if index in of_tabs else 0
                if inner.stretch(index) != wanted:
                    inner.setStretch(index, wanted)
            tabs = [tab for tab in every if not tab.isHidden()]
            front = next((index for index, tab in enumerate(tabs) if tab.isActiveTab()), -1)
            for index, tab in enumerate(tabs):
                divided = "false" if index in (front, front - 1, len(tabs) - 1) else "true"
                if tab.property("divided") != divided:
                    tab.setProperty("divided", divided)
                    tab.style().unpolish(tab)
                    tab.style().polish(tab)
                    tab.update()

    def _github_panel(self) -> QWidget:
        """The GitHub panel: a strip for getting about GitHub over its stack of panes.

        The strip has what a browser tab would have given: back, forward, reload, a way home, and
        an address to type in. Its keys are taken away while you type in a terminal or read the
        details; see _scope_keys. Ctrl+F finds in the page, in a box over its top right.

        Qt's web view has no keys of its own for any of these: in Chrome they belong to the browser
        around the page, not to the page, so each one this window has is one the strip gives it here.
        """
        bar = self.bar = QToolBar()
        bar.setMovable(False)
        bar.setIconSize(QSize(20, 20))            # Chrome's size, or Safari's on a Mac: see _style_browsing
        self._keys: list[tuple[QAction, list[QKeySequence]]] = []

        def action(text: str, tip: str, run, command: str | None = None, *, button: bool = True) -> QAction:
            made = self._command(text, run, command)
            if command:
                made.setToolTip(f"{tip} ({key_names(made.shortcuts())})")
                self._keys.append((made, made.shortcuts()))
            else:
                made.setToolTip(tip)
            if button:
                bar.addAction(made)
            return made

        self.back = action("Back", "Back", lambda: self._browse("back"), "back")
        self.forward = action("Forward", "Forward", lambda: self._browse("forward"), "forward")
        self.reload = action("Reload", "Reload", lambda: self._browse("reload"), "reload")
        self.home = action("Home", "Back to this pull request's own page", self.go_home, "home")

        # Where the pane is, to read and to copy, and a place to type another address to go to; see AddressBox.
        # It cannot be typed in while the panel has no page to send anywhere.
        self.address = AddressBox(self._go_typed)
        self.address.setReadOnly(True)
        self.address.setFrame(False)
        self.address.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.address.setAccessibleName("Address of the page in the GitHub panel")
        bar.addWidget(self.address)

        self.outside = action("Open in browser", "Open this page in your usual browser", self._open_outside)
        # The key for the strip's close button, which puts the panels away and closes nothing; it has no button here.
        self.close_action = action(
            "Close panels", "Close panels: give the list the whole window", self.put_panels_away, "close", button=False
        )
        # Chrome's keys for finding in the page and for typing an address, with no buttons. They are the
        # panel's only while the keyboard is in it, as the page is all they are for.
        self.find_action = action("Find", "Find in this page", self.open_find, "find", button=False)
        self.address_action = action("Address", "Type an address to go to", self.edit_address, "address", button=False)
        self._panel_keys = (self.find_action, self.address_action)
        self._finding_again: tuple[QAction, ...] = ()       # a Mac's Find Next and the rest: see _mac_menus

        # A line under the strip that fills as the GitHub pane loads. It keeps its place when idle,
        # so nothing below it jumps.
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        self.progress.setStyleSheet(
            f"QProgressBar {{ border: 0; background: transparent; }} QProgressBar::chunk {{ background: {self._highlight}; }}"
        )
        self.progress.setAccessibleName("How far the GitHub panel has loaded")

        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(bar)
        self.rule = None
        if MAC:
            # On a Mac, as under Safari's toolbar, a hairline between the strip and the page, and the loading line over
            # it while a page loads, taking no room of its own. Coloured in _style_browsing.
            self.rule = QFrame()
            self.rule.setFixedHeight(1)
            layout.addWidget(self.rule)
            self.progress.setParent(panel)
            self.progress.setFixedHeight(2)
            self._progress_lies = Overlaid(self.progress, self.stacks["github"], 2)
        else:
            layout.addWidget(self.progress)
        layout.addWidget(self.stacks["github"], 1)
        # Made after the stack, so that it is drawn over it.
        self.finder = FindBar(self.stacks["github"], panel)
        self.stacks["github"].currentChanged.connect(lambda _index: self._github_pane_changed())
        self._style_browsing()
        return panel

    def _style_browsing(self) -> None:
        """Make the GitHub panel's buttons look like Chrome's. Back, forward, reload, home and open in browser are
        plain pictures, a little quieter than the words around them and fainter on a button that cannot be used
        just then, each in a circle that shows as the pointer comes over it. The address is a longer pill, faintly
        filled in, that turns the color of a box to type in, ringed in the theme's highlight, while the keyboard is
        in it. The find box's buttons are drawn as these are. Done again when the desktop goes from light to dark,
        for the color of its words."""
        words = self.palette().color(QPalette.ColorRole.ButtonText)
        tint = f"{words.red()}, {words.green()}, {words.blue()}"
        if self.rule is not None:
            self.rule.setStyleSheet(f"background: {_hairline().name()};")
            # Qt draws a Mac's toolbar with a line of its own along its foot, in the theme's "dark", a light grey even
            # when the desktop is dark: the hairline under it is the one line there.
            self.bar.setStyleSheet("QToolBar { border: 0; background: transparent; }")
        under_pointer = (
            f"QToolButton:hover:enabled {{ background: rgba({tint}, 0.09); }}"
            f"QToolButton:pressed:enabled {{ background: rgba({tint}, 0.16); }}"
        )
        # Chrome's sizes, or on a Mac Safari's: smaller pictures, in a strip a little less tall. See STRIP_SIZES.
        size = STRIP_SIZES["mac" if MAC else "linux"]
        round_ = size["round"]
        self.bar.setIconSize(QSize(size["icon"], size["icon"]))
        self.address.setStyleSheet(
            f"QLineEdit {{ border: 2px solid transparent; border-radius: {round_}px; padding: 0 10px; min-height: {size['field']}px;"
            f" margin: 0 4px 0 6px; background: rgba({tint}, 0.06); }}"
            f"QLineEdit:focus {{ border-color: {self._highlight}; background: palette(base); }}"
            "QLineEdit:read-only { background: transparent; }"           # nothing in the panel to send anywhere
        )
        self.finder.restyle(words)
        circle = (
            f"QToolButton {{ border: 0; border-radius: {round_}px; padding: {size['padding']}px; margin: 0 1px;"
            " background: transparent; }"
        )
        # Open in browser among them: its words are its tooltip, and on a Mac its item in the File menu.
        for name, icon in _symbols(_browsing(words)).items():
            action = getattr(self, name)
            action.setIcon(icon)
            self.bar.widgetForAction(action).setStyleSheet(circle + under_pointer)

    def _refresh_bar(self) -> None:
        """Make the strip describe the GitHub panel's pane. While it holds none, there is nothing to describe."""
        view = self.github_view()
        browsing = view is not None
        self.back.setEnabled(browsing and view.history().canGoBack())
        self.forward.setEnabled(browsing and view.history().canGoForward())
        self.reload.setEnabled(browsing)
        self.home.setEnabled(browsing and bool(view.property("home")))
        self.outside.setEnabled(browsing)
        self.find_action.setEnabled(browsing)
        for made in self._finding_again:
            made.setEnabled(browsing)
        self.address_action.setEnabled(browsing)
        self.close_action.setEnabled(self.current is not None)
        url = view.url() if browsing else QUrl()
        self.address.setReadOnly(not browsing)
        self.address.show_address(url.toString() if url.scheme() in ("http", "https") else "")
        self._show_progress()
        self._scope_keys()

    def _focus_moved(self, _old, _new) -> None:
        self._scope_keys()

    def _scope_keys(self) -> None:
        """Give the strip its keys only where they cannot be meant for the page you are in.

        In a terminal every key is Claude Code's: Ctrl+W, F5, Ctrl+R and the Alt arrows included.
        The details and the notes are each one page of this app, with nothing to go back to or
        reload; there Ctrl+W still puts the panels away. Ctrl+F and Ctrl+L are the GitHub panel's only while
        the keyboard is in it: its page, its address, or its find box. The strip's buttons work
        whatever has the keyboard.

        On a Mac the window's keys are the Command key's, which a terminal has no use for: its Control
        keys are Claude Code's whatever the window does. So there a terminal is as the details are, and
        ⌘W puts the panels away from it.
        """
        focused = QApplication.focusWidget()
        side = None
        for panel, slot in self.slots.items():
            if focused is not None and slot.isAncestorOf(focused):
                side = self.stacks[panel].currentWidget().property("side")
        in_terminal = side == "claude"
        in_details = side in ("details", "notes")      # the details or the notes, or a Claude panel with no review
        for action, keys in self._keys:
            if action in self._panel_keys:
                off = side != "github"
            elif in_terminal and not MAC:
                off = True
            else:
                off = (in_details or in_terminal) and action is not self.close_action
            wanted = [] if off else keys
            if action.shortcuts() != wanted:
                action.setShortcuts(wanted)

    def go_home(self) -> None:
        """Take the GitHub pane back to its pull request's own page, wherever it has wandered."""
        view = self.github_view()
        if view is not None and view.property("home"):
            view.setUrl(QUrl(view.property("home")))

    def _browse(self, how: str) -> None:
        """Go back or forward, or reload, in the GitHub panel's pane."""
        view = self.github_view()
        if view is not None:
            getattr(view, how)()

    def _open_outside(self) -> None:
        view = self.github_view()
        if view is not None and view.url().scheme() in ("http", "https"):
            QDesktopServices.openUrl(view.url())

    def edit_address(self) -> None:
        """Take the keyboard to the GitHub panel's address, all of it picked out, to type another over it."""
        if self.github_view() is not None:
            self.address.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self.address.selectAll()

    def _go_typed(self) -> None:
        """Send the GitHub panel's pane to the address typed in its strip, and the keyboard back to the page.

        The pane goes there as it would follow a link: it may be another pull request's page, or not
        GitHub's at all. What is not an address (see typed_address) stays as it was typed, to put right.
        """
        view = self.github_view()
        address = typed_address(self.address.text())
        if view is None or address is None:
            return
        self.address.setModified(False)
        self.address.show_address(address)           # until the page says where it has got to
        view.setUrl(QUrl(address))
        view.setFocus()

    def open_find(self) -> None:
        """Open the find box over the GitHub panel's page, or take the keyboard back to it if it is open."""
        view = self.github_view()
        if view is not None:
            self.finder.open_on(view)

    def find_again(self, backward: bool = False) -> None:
        """Go to the next match in the GitHub panel's page of what was last looked for, or the one before: ⌘G and ⇧⌘G
        on a Mac. With the find box closed, it opens again, and finds its words on the page from the top. With nothing
        looked for yet, it opens, to type in."""
        view = self.github_view()
        if view is None:
            return
        if not self.finder.field.text() or self.finder.view is not view or self.finder.isHidden():
            self.finder.open_on(view)
        else:
            self.finder.find(backward=backward)

    def use_selection_for_find(self) -> None:
        """Look for the words picked out in the GitHub panel's page, as ⌘E does on a Mac: ⌘G then goes to the next."""
        view = self.github_view()
        picked = view.selectedText().strip() if view is not None else ""
        if picked:
            self.finder.field.setText(picked)          # found as it is typed there, if the box is open on this page

    def _github_pane_changed(self) -> None:
        """Close the find box once the pane it finds in is no longer the one in the GitHub panel."""
        if self.finder.view is not None and self.finder.view is not self.github_view():
            self.finder.close_find()

    # ------------------------------------- the window's commands, and a Mac's menu bar

    def _command(self, text: str, run, command: str | None = None) -> QAction:
        """One of the window's commands, with its keys on this computer if it has any (see keys_for).

        Its keys work wherever the keyboard is in the window, unless _scope_keys takes them away. A page,
        or a box, keeps the keys it types or edits with while you are typing in it.
        """
        made = QAction(text, self)
        made.triggered.connect(run)
        if command:
            made.setShortcuts(keys_for(command))
            made.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            self.addAction(made)
        return made

    def _mac_menus(self) -> None:
        """The menu bar a Mac app has at the top of the screen, with the window's commands and their keys.

        Only on a Mac: elsewhere the window has no menu bar, and is the list and its panels edge to edge.
        The commands are the ones the window has anyway, so a key and its menu item are one thing, and
        an item whose command cannot be used just then is greyed, as its button is. Qt moves About to
        the menu named after the app, beside the Hide and Quit it puts there itself.
        """
        bar = self.menuBar()
        self.address_action.setText("Open Location…")
        self.outside.setText("Open in Browser")
        self.close_action.setText("Close Panels")
        self.find_action.setText("Find…")
        self.reload.setText("Reload Page")

        file = bar.addMenu("File")
        file.addActions([self.address_action, self.outside])
        file.addSeparator()
        file.addAction(self.close_action)

        edit = bar.addMenu("Edit")
        self.edits = {}
        for how, (text, *_ways) in EDITS.items():
            if how == "cut":
                edit.addSeparator()
            self.edits[how] = self._command(text, lambda _checked=False, how=how: self.edit(how), how)
            edit.addAction(self.edits[how])
        edit.addSeparator()
        edit.addAction(self.find_action)
        # A Mac's keys for finding again: the GitHub panel's, as Find is, only while the keyboard is in it.
        self._finding_again = (
            self._command("Find Next", lambda: self.find_again(), "find next"),
            self._command("Find Previous", lambda: self.find_again(backward=True), "find previous"),
            self._command("Use Selection for Find", self.use_selection_for_find, "use selection"),
        )
        for made in self._finding_again:
            self._keys.append((made, made.shortcuts()))
            edit.addAction(made)
        self._panel_keys = (*self._panel_keys, *self._finding_again)

        view = bar.addMenu("View")
        view.addAction(self.list_key)
        view.addSeparator()
        view.addAction(self.reload)
        view.addSeparator()
        view.addActions([self.actual_size, self.zoom_in, self.zoom_out])

        go = bar.addMenu("Go")                     # as Finder has it; Safari's is History
        go.addActions([self.back, self.forward, self.home])

        window = bar.addMenu("Window")
        window.addAction(self._command("Minimize", self.showMinimized, "minimize"))
        window.addAction(self._command("Zoom", lambda: self.showNormal() if self.isMaximized() else self.showMaximized()))

        help_menu = bar.addMenu("Help")
        help_menu.addAction(self._command(f"{APP_NAME} Help", lambda: QDesktopServices.openUrl(QUrl(HELP))))
        about = self._command(f"About {APP_NAME}", self._about)
        about.setMenuRole(QAction.MenuRole.AboutRole)
        help_menu.addAction(about)
        # Qt moves this one to the app's menu too, as Settings…
        self.settings_action = self._command("Settings…", self.open_settings, "settings")
        self.settings_action.setMenuRole(QAction.MenuRole.PreferencesRole)
        self.settings_action.setEnabled(self.config_path is not None)
        file.addAction(self.settings_action)

    def edit(self, how: str) -> None:
        """Undo, redo, cut, copy, paste or select all (see EDITS) in whatever has the keyboard: a box of the window's own, or a page.

        While you type in a page, or in a box, it keeps these keys for itself, so the Edit menu's keys only come
        here from the rest of a page: to copy what you picked out of its words, say, or to pick out all of them.
        Chosen from the menu, the command is done wherever the keyboard is.
        """
        _text, method, page_action = EDITS[how]
        focused = QApplication.focusWidget()
        if isinstance(focused, QLineEdit):
            getattr(focused, method)()
            return
        while focused is not None and not isinstance(focused, QWebEngineView):
            focused = focused.parentWidget()
        if focused is not None:
            focused.page().triggerAction(page_action)

    def open_settings(self) -> None:
        """Open the configuration file in the Mac's own text editor, for its Settings item.

        The settings are that file, with each one explained in it. Review Docket reads it as it starts, so
        what you change there takes effect when you next open the window.
        """
        if self.config_path is not None:
            QProcess.startDetached("open", ["-t", str(self.config_path)])

    def _about(self) -> None:
        try:
            which = f" {version('review-docket')}"
        except PackageNotFoundError:
            which = ""
        QMessageBox.about(
            self, f"About {APP_NAME}", f"{APP_NAME}{which}\n\nTrack the pull requests you review, write, or watch."
        )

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
        if not (sizes and len(sizes) == 2 and min(sizes) > 0 and self.restoreGeometry(geometry)):
            screen = QApplication.primaryScreen().availableGeometry()
            self.resize(int(screen.width() * 0.92), int(screen.height() * 0.9))
            sizes = self.divided(self.width())
        # Where the divider goes once something is beside the list. Until then the list has the window to itself,
        # and so it is never put away to begin with, whatever it was left as.
        self._sizes = sizes
        self.splitter.setSizes(sizes)

    def divided(self, width: int) -> list[int]:
        """Where the divider goes in a window this wide until it is moved: the list's share of it, and the panels the rest."""
        across = width - self.splitter.handleWidth()
        return [round(across * LIST_SHARE), across - round(across * LIST_SHARE)]

    def reopen(self) -> None:
        """Open the pull request that was beside the list when the window last closed, with the panel that was in front.

        The server is asked first whether it is still on the list. One that has left it since, merged
        or closed say, is not opened, and the list has the window to itself, as it does the first time
        the window opens; so it does if the server cannot say. Anything opened before the server
        answers is left on show.
        """
        if self._reopening is None:
            return
        request = QNetworkRequest(QUrl(f"{self.base}/pr/{quote(self._reopening[0], safe='')}/status"))
        request.setTransferTimeout(10_000)
        reply = self.network.get(request)
        reply.finished.connect(lambda: self._reopen_came(reply))

    def _reopen_came(self, reply: QNetworkReply) -> None:
        """Open the pull request from last time, now that the server has said whether it is still on the list.

        What the server says includes which review the pull request has, so that a Claude panel in
        front shows its terminal at once and not the offer to start one. The keyboard stays in the
        list, where the window starts it: you did not ask for the terminal this time.
        """
        reply.deleteLater()
        waiting, self._reopening = self._reopening, None
        if waiting is None or reply.error() != QNetworkReply.NetworkError.NoError:
            return
        try:
            status = json.loads(bytes(reply.readAll().data()).decode("utf-8"))
        except ValueError:
            return
        if not isinstance(status, dict) or status.get("tracked") is not True:
            return
        row, tab = waiting
        if isinstance(status.get("review"), str):
            self.learn(row, status["review"])
        if isinstance(status.get("github"), str):
            self.addresses[row] = status["github"]       # its GitHub panel starts there
        focused = self.focusWidget()
        in_list = focused is not None and (focused is self.list or self.list.isAncestorOf(focused))
        self.show_row(row, tab)
        if in_list:
            self.list.setFocus()

    def _save_state(self, *, layout: bool) -> None:
        """Write down the zoom, how each pull request's panels are arranged and the page its GitHub panel was
        left on; and with `layout` the window's size, the divider's place, and the pull request beside the list
        as well.

        The zoom, the arrangements and the pages are saved the moment they change, so that they survive the window
        being killed. The window's size is only read off it when it closes, and so is what is beside
        the list: the pull request on show and the panel in front, for the window to open again next
        time (see reopen). A page that is no pull request's is not opened again. The divider's place
        is where it was while the list and the panels were both on show. All of it is kept under the
        data directory, on this machine only, sensitive pull requests and all.

        What older windows wrote down that means nothing now is left out: the tab each pull request
        was left on before there were panels, and whether the list was put away.
        """
        if not self.remember:
            return
        self._save_soon.stop()
        state = {key: value for key, value in self._kept.items() if key not in ("tabs", "list")}
        state.update(
            zoom=dict(self.zoom),
            layouts={row: {"docking": arrangement} for row, arrangement in self.arrangements.items()},
            left_on=dict(self.left_on),
        )
        if layout:
            state["geometry"] = bytes(self.saveGeometry().toBase64()).decode()
            both = not self.list.isHidden() and not self.beside.isHidden()
            state["splitter"] = self.splitter.sizes() if both or not self._sizes else self._sizes
            if self.row is not None:
                state["beside"] = {"row": self.row, "tab": self.tab() or FIRST_PANEL}
            elif self._reopening is None:
                # Nothing beside the list. One closed before the server answered about last time's is still to open.
                state.pop("beside", None)
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps(state), encoding="utf-8")
        except OSError:
            return        # not being remembered is no reason to stop working, or to refuse to close
        self._kept = state

    def closeEvent(self, event) -> None:  # noqa: N802
        self._save_notes()
        self._capture()
        self._save_state(layout=True)
        super().closeEvent(event)

    def _save_notes(self) -> None:
        """Have every Notes page save what it has not yet saved, and wait until they all have, or FLUSH_WAIT at most."""
        pages = [view.page() for view in self.panes.values() if view.property("side") == "notes"]
        if not pages:
            return
        waiting = QEventLoop()
        left = [len(pages)]

        def answered(_saved) -> None:
            left[0] -= 1
            if left[0] == 0:
                waiting.quit()

        enough = QTimer(waiting)
        enough.setSingleShot(True)
        enough.timeout.connect(waiting.quit)
        for page in pages:
            page.runJavaScript(FLUSH, answered)
        if left[0]:
            enough.start(FLUSH_WAIT)
            waiting.exec()

    def release(self) -> None:
        """Let go of every page before the browser profile they belong to. Qt insists on that order."""
        for signal, slot in (
            (QApplication.instance().focusChanged, self._focus_moved),
            (QApplication.styleHints().colorSchemeChanged, self._scheme_changed),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._save_soon.stop()
        self._taking_back.stop()
        self._status_soon.stop()
        self._sessions_soon.stop()
        self._pulse.stop()
        self._retint.stop()
        self._released = True
        self._reopening = None            # should the server answer about last time's pull request now, nothing opens
        for view in (self.list, *self.panes.values(), *self._going.values()):
            page = view.page()
            view.setPage(None)
            page.deleteLater()
        self.panes.clear()
        self._going.clear()
        self.current = self.row = None
        # Carry the deletions out now, not whenever the event loop next turns: by then the profile may be gone.
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
        # Then the profile, with everything it holds open: its cookies, its cache, its browser's own processes.
        self.profile.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


def name_this_app() -> None:
    """On a Mac, have the menu bar call the app Review Docket, not "python" or "review-docket".

    A Mac names an app's menu, and its About, Hide and Quit, from the app bundle its program is in. This
    one's program is Python, which is in none, even when the window is opened from Review Docket's own
    bundle (see launcher): that bundle names it in the Dock and the app switcher, and nowhere else. So
    the name is given here, through the Objective-C runtime, where Foundation would have read it from a
    bundle, before Qt starts and reads it. Anything that goes wrong leaves the name as it was.
    """
    if not MAC:
        return
    try:
        import ctypes
        import ctypes.util

        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        ctypes.cdll.LoadLibrary(ctypes.util.find_library("Foundation"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]

        def call(*arguments, returns=ctypes.c_void_p):
            """objc_msgSend, typed for one kind of call, as it must be on Apple's chips."""
            return ctypes.cast(objc.objc_msgSend, ctypes.CFUNCTYPE(returns, ctypes.c_void_p, ctypes.c_void_p, *arguments))

        send, send_text = call(), call(ctypes.c_char_p)
        send_one, send_two = call(ctypes.c_void_p, returns=None), call(ctypes.c_void_p, ctypes.c_void_p, returns=None)
        selector, cls = objc.sel_registerName, objc.objc_getClass
        name = send_text(cls(b"NSString"), selector(b"stringWithUTF8String:"), APP_NAME.encode())
        key = send_text(cls(b"NSString"), selector(b"stringWithUTF8String:"), b"CFBundleName")
        info = send(send(cls(b"NSBundle"), selector(b"mainBundle")), selector(b"infoDictionary"))
        if info:
            send_two(info, selector(b"setObject:forKey:"), name, key)
        send_one(send(cls(b"NSProcessInfo"), selector(b"processInfo")), selector(b"setProcessName:"), name)
    except (OSError, AttributeError, TypeError, ValueError):
        pass


def _hairline() -> QColor:
    """A line between parts of the window, as a Mac draws one under a toolbar: a step darker than the window, light or dark."""
    window = QApplication.palette().color(QPalette.ColorRole.Window)
    return _blend(window, QColor("black"), 0.45 if _is_dark() else 0.15)


def _room_around_name(tab: QWidget) -> tuple[int, int]:
    """The room ADS's own layout of a tab leaves before its name and after it, in pixels: before, its margin; after,
    its margin, its spacing either side of the close button, and the button itself, if it shows. The icon of a tab
    that has one is not counted: see DocketWindow._draw_mark.

    ADS works these out from the height of a line of the name's type, and leaves more room after the name than
    before it. They are measured here, not worked out, so that they stay right whatever size the desktop's type is.
    """
    layout = tab.layout()
    margins = layout.contentsMargins()
    name = tab.findChild(QLabel, "dockWidgetTabLabel")
    at = layout.indexOf(name) if name is not None else -1
    after = margins.right()
    for index in range(at + 1, layout.count()) if at >= 0 else ():
        item = layout.itemAt(index)
        if item.spacerItem() is not None or (item.widget() is not None and not item.widget().isHidden()):
            after += item.sizeHint().width()
    return margins.left(), after


def _blend(one: QColor, other: QColor, share: float) -> QColor:
    """`one` with `share` of `other` mixed in: 0 for `one` as it is, 1 for `other`."""
    return QColor.fromRgbF(*(a + (b - a) * share for a, b in zip(one.getRgbF()[:3], other.getRgbF()[:3], strict=True)))


def _is_dark() -> bool:
    """Say whether the desktop is set to dark. Where Qt cannot tell, go by the colours it was given."""
    scheme = QApplication.styleHints().colorScheme()
    if scheme == Qt.ColorScheme.Unknown:
        return QApplication.palette().window().color().lightness() < 128
    return scheme == Qt.ColorScheme.Dark


def app_icon() -> QIcon:
    """The app's icon: the full drawing as an SVG, sharp at any size, with a simpler one
    for each small size. Qt uses a small one where the size matches and draws the SVG otherwise.

    On a Mac it is the icon drawn for one, in Apple's shape, as the app bundle has it (see
    launcher.MAC_ICON). Set on the app, it is the one in the Dock, however the window was opened.
    """
    if MAC and launcher.MAC_ICON.is_file():
        return QIcon(str(launcher.MAC_ICON))
    icon = QIcon(str(launcher.ICONS / f"{launcher.NAME}.svg"))
    for size, png in launcher.small_icons().items():
        icon.addFile(str(png), QSize(size, size))
    return icon


def _symbols(pictures: dict[str, QIcon]) -> dict[str, QIcon]:
    """On a Mac, the SF Symbol for each picture that has one (see SYMBOLS); elsewhere, or where Qt has none, the picture."""
    if not MAC:
        return pictures
    found = {name: QIcon.fromTheme(SYMBOLS[name]) for name in pictures if name in SYMBOLS}
    return {name: picture if found.get(name) is None or found[name].isNull() else found[name] for name, picture in pictures.items()}


def _browsing(colour: QColor) -> dict[str, QIcon]:
    """The pictures for back, forward, reload and home, in the shapes Chrome gives them: an arrow each way, a
    circle not quite closed with a head on one end, and a house. Open in browser is the usual picture for going
    somewhere else, as a Mac's own is: a box, open at its top right, with an arrow going out of it there. Drawn
    here, in the color of the words beside them, because a style's own may be anything: solid triangles, a blue
    swirl for reload, a folder for home.
    """

    def reload(painter: QPainter) -> None:
        # Most of a circle, from its top right round against the clock to a little below its right, and on the
        # end it started from, a head that points on round it.
        painter.drawArc(QRectF(13, 13, 38, 38), 45 * 16, 300 * 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour)
        painter.drawPolygon(QPolygonF([QPointF(35, 29.5), QPointF(53.5, 29.5), QPointF(53.5, 11)]))

    return _pictures(colour, {
        "back": _lines([(31, 13), (12, 32), (31, 51)], [(12, 32), (52, 32)]),          # a head pointing left, and its shaft
        "forward": _lines([(33, 13), (52, 32), (33, 51)], [(52, 32), (12, 32)]),
        "reload": reload,
        "home": _lines(
            [(7, 33), (32, 10), (57, 33)],                    # the roof
            [(15, 27), (15, 55), (49, 55), (49, 27)],         # the walls
            [(27, 55), (27, 40), (37, 40), (37, 55)],         # the door
        ),
        "outside": _lines(
            [(28, 16), (14, 16), (14, 50), (48, 50), (48, 36)],   # the box, open at its top right
            [(31, 33), (52, 12)],                                 # the arrow's shaft, going out through the opening
            [(38, 12), (52, 12), (52, 26)],                       # and its head, past the box's corner
        ),
    })


def _finding(colour: QColor) -> dict[str, QIcon]:
    """The pictures for the find box's buttons, as Chrome's are: a chevron up for the match before, one down for the
    next, and a cross to close the box. Drawn as the strip's are, and for the same reason."""
    return _pictures(colour, {
        "previous": _lines([(14, 41), (32, 23), (50, 41)]),
        "next": _lines([(14, 23), (32, 41), (50, 23)]),
        "closer": _lines([(18, 18), (46, 46)], [(46, 18), (18, 46)]),
    })


def _lines(*outlines):
    """A picture of lines, each through the points given, on a square 64 across."""

    def paint(painter: QPainter) -> None:
        for outline in outlines:
            painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in outline]))

    return paint


def _pictures(colour: QColor, shapes: dict) -> dict[str, QIcon]:
    """Draw each of the shapes as a button's picture, in round-ended strokes of `colour`.

    Like Chrome's, each is a little quieter than the words, and fainter still while its button cannot be used.
    Each is drawn solid and then faded as a whole, so that where its strokes cross is no darker than the rest.
    """
    side = 64
    icons = {}
    for name, paint in shapes.items():
        drawn = QPixmap(side, side)
        drawn.fill(Qt.GlobalColor.transparent)
        painter = QPainter(drawn)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(colour, 5.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        paint(painter)
        painter.end()
        icon = QIcon()
        for mode, strength in ((QIcon.Mode.Normal, 0.8), (QIcon.Mode.Disabled, 0.3)):
            faded = QPixmap(side, side)
            faded.fill(Qt.GlobalColor.transparent)
            painter = QPainter(faded)
            painter.setOpacity(strength)
            painter.drawPixmap(0, 0, drawn)
            painter.end()
            icon.addPixmap(faded, mode)
        icons[name] = icon
    return icons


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


def _binoculars(colour: QColor) -> QIcon:
    """Binoculars, as the list draws them before the sentence of a pull request you only watch: two lenses a little
    above the middle, the barrels above them, and the bridge between. Drawn on the list's 16-unit grid, four times
    over, in the colour given."""
    side = 64
    picture = QPixmap(side, side)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(side / 16, side / 16)
    painter.setPen(QPen(colour, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for middle in (4.25, 11.75):
        painter.drawEllipse(QPointF(middle, 9.25), 2.75, 2.75)
    painter.drawPolyline(QPolygonF([QPointF(1.6, 8.7), QPointF(3.1, 2.75), QPointF(5.6, 2.75), QPointF(7, 8.6)]))
    painter.drawPolyline(QPolygonF([QPointF(14.4, 8.7), QPointF(12.9, 2.75), QPointF(10.4, 2.75), QPointF(9, 8.6)]))
    painter.drawLine(QPointF(6.3, 5.75), QPointF(9.7, 5.75))
    painter.end()
    return QIcon(picture)


def _mark(marked: str, words: QColor, dark: bool, strength: float = 1.0, colours: dict = MARK_COLORS) -> QIcon:
    """The Claude tab's mark, as the list's row draws it before its words: a dot, or for a session that may be stuck,
    a ring. It is drawn at the right of a square as big as a tab's icon, by the name, `strength` strong. A session
    at work is in the tab's words' color, and the others in the list's own colors.
    """
    side = 64
    picture = QPixmap(side, side)
    picture.fill(Qt.GlobalColor.transparent)
    color = QColor(words) if marked == "busy" else QColor(colours[marked]["dark" if dark else "light"])
    radius = side * MARK_SHARE / 2
    middle = QPointF(side - radius, side / 2)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setOpacity(strength)
    if marked == "stuck":
        ring = side * 1.5 / 16                         # 1.5 pixels of 16
        painter.setPen(QPen(color, ring))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(middle, radius - ring / 2, radius - ring / 2)
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(middle, radius, radius)
    painter.end()
    return QIcon(picture)


def _tabs_reset(colour: QColor) -> QIcon:
    """A window with three tabs along its top, the first filled in, and an arrow going back round in it: the
    panels put back as they started. Drawn here, in the colour of the words around it, like the list's button."""
    side = 64
    picture = QPixmap(side, side)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    shade = QColor(colour)
    shade.setAlpha(110)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(shade)
    painter.drawRect(QRect(8, 12, 15, 11))                              # the tab in front, filled in
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(colour, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawRoundedRect(QRect(6, 10, 52, 44), 7, 7)                 # the window
    painter.drawLine(QPointF(6, 24), QPointF(58, 24))                   # the foot of the tabs
    painter.drawLine(QPointF(23, 12), QPointF(23, 24))                  # between them
    painter.drawLine(QPointF(40, 12), QPointF(40, 24))
    # Three quarters of a circle, from its top round to its right, going against the clock, with a head
    # that points on, upward.
    painter.setPen(QPen(colour, 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawArc(QRectF(23.5, 30.5, 17, 17), 90 * 16, 270 * 16)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(colour)
    painter.drawPolygon(QPolygonF([QPointF(40.5, 31.8), QPointF(34.5, 39), QPointF(46.5, 39)]))
    painter.end()
    return QIcon(picture)


def _cross(colour: QColor) -> QIcon:
    """A cross, the usual picture for closing something, for the strip's button that puts the panels away. Drawn as the
    strip's other pictures are, in the colour of the words around it and with as heavy a line, but smaller across than
    their windows, as a cross with no box round it looks bigger than it is."""
    side = 64
    picture = QPixmap(side, side)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(colour, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawLine(QPointF(16, 16), QPointF(48, 48))
    painter.drawLine(QPointF(48, 16), QPointF(16, 48))
    painter.end()
    return QIcon(picture)


def _unsized(state: QByteArray) -> str:
    """ADS's record of an arrangement, as words, with the sizes of its places left out."""
    return SIZES.sub("", bytes(qUncompress(state)).decode("utf-8", "replace"))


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
    base: str, data_dir: Path, *, keep_open: int = KEEP_OPEN, terminal_theme: str = "auto", check: Path | None = None,
    config_path: Path | None = None, focus_follows_mouse: bool = False,
) -> int:
    """Open the window and stay until it is closed.

    `check` is for testing the window without a person: it loads the list, opens the
    first public pull request beside it the way a click on its title would, saves a
    picture of the window to that path, prints what it found, and quits.
    """
    if QApplication.instance() is None:
        name_this_app()
    app = QApplication.instance() or QApplication(["review-docket"])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName(launcher.NAME)       # matches the launcher's file name, so the desktop pairs them
    app.setWindowIcon(app_icon())
    window = DocketWindow(base, data_dir, keep_open, terminal_theme, config_path, focus_follows_mouse)
    window.show()
    if check is not None:
        _check(app, window, check)       # which opens a pull request of its own choosing, not yours from last time
    else:
        window.reopen()
    code = app.exec()
    window.release()
    return code


def complain(message: str) -> None:
    """Say why the window could not open, in a dialog. Opened from the desktop, nobody sees what it prints."""
    if QApplication.instance() is None:
        name_this_app()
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
        found["panels"] = window.visible()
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
    window._sizes = window.divided(1680)       # once the pull request is beside the list, which leaves the window as it is

    def list_loaded(ok: bool) -> None:
        if found["list_loaded"]:
            return
        found["list_loaded"] = ok
        QTimer.singleShot(1200, lambda: window.list.page().runJavaScript(click, clicked))

    window.list.loadFinished.connect(list_loaded)
    QTimer.singleShot(40000, lambda: (print(json.dumps({**found, "timed_out": True})), app.quit()))
