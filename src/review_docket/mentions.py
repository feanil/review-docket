"""Places on GitHub where you, or a team you are on, were mentioned lately.

Two halves. Finding a mention in what someone wrote: the sync reads each thread's
conversation and keeps the comments that name you, with a few lines around the name.
And the list the @ button on the top bar opens: a row for each issue or pull request,
its latest mention first, saying whether it is on your list already and what you can do
with it if it is not.

A mention inside a quoted reply or a block of code is not one: a reply that quotes an
earlier mention would otherwise count it a second time. Mentions by bots, and your own,
are left out.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from .config import Config
from .state import StateStore
from .views import HIDDEN_REF, HIDDEN_TITLE, long_age, safe_url, short_age

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# How much of a comment the list shows around the mention: a little of what led up to it, more of what follows.
BEFORE = 100
AFTER = 240
# Repository permissions that allow asking someone for a review.
MAY_REQUEST = {"TRIAGE", "WRITE", "MAINTAIN", "ADMIN"}
PLACES = {"description": "in the description", "comment": "in a comment", "review": "in a review"}

_COMMENTS = re.compile(r"<!--.*?(-->|\Z)", re.S)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_QUOTED = re.compile(r"^\s*>")
_INLINE_CODE = re.compile(r"`+[^`\n]*`+")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_TAG = re.compile(r"</?[A-Za-z][^>\n]*>")
_EMPHASIS = re.compile(r"\*\*|__")


@dataclass(frozen=True)
class Found:
    """A mention, as the sync found it in a thread."""

    id: str
    actor: str | None
    created_at: str
    place: str           # description, comment, review, or line
    path: str | None     # the file a line comment is on
    url: str | None
    whom: str            # 'you', or the team: 'org/slug'
    excerpt: str


# ---------------------------------------------------------------- finding


def plain_text(body: str | None) -> str:
    """What someone wrote, as words on one line: without quoted replies, code, markup, or hidden comments."""
    if not body:
        return ""
    lines = []
    fence = None
    for line in _COMMENTS.sub(" ", body).splitlines():
        opening = _FENCE.match(line)
        if fence is not None:
            if opening and opening.group(1)[0] == fence[0] and len(opening.group(1)) >= len(fence):
                fence = None
            continue
        if opening:
            fence = opening.group(1)
            continue
        if not _QUOTED.match(line):
            lines.append(line)
    # Code in a line stays, as words, but a name in it is not a mention: a word joiner after its @ keeps it from
    # reading as one, and shows as nothing.
    text = _INLINE_CODE.sub(lambda code: " " + code.group(0).strip("`").replace("@", "@\u2060") + " ", "\n".join(lines))
    for pattern, replacement in ((_IMAGE, " "), (_LINK, r"\1"), (_TAG, " "), (_EMPHASIS, "")):
        text = pattern.sub(replacement, text)
    return " ".join(text.split())


def _handle(name: str) -> str:
    """A pattern for @name standing alone: not part of an address, a longer name, or a team's name."""
    tail = r"(?![\w-])" if "/" in name else r"(?![\w-]|/\w)"
    return rf"(?<![\w@./-])@{re.escape(name)}{tail}"


def find_mention(text: str, login: str, teams: Sequence[str] = ()) -> tuple[int, int, str] | None:
    """Where `text` first mentions you, or failing that one of your teams: (start, end, whom).

    `whom` is 'you' or the team's 'org/slug'.
    """
    if login:
        match = re.search(_handle(login), text, re.IGNORECASE)
        if match:
            return match.start(), match.end(), "you"
    found = None
    for team in teams:
        match = re.search(_handle(team), text, re.IGNORECASE)
        if match and (found is None or match.start() < found[0]):
            found = (match.start(), match.end(), team.lower())
    return found


def excerpt(text: str, start: int, end: int) -> str:
    """The words around a mention: from a little before it to rather more after, cut at word breaks."""
    begin = max(0, start - BEFORE)
    if begin > 0:
        space = text.find(" ", begin, start)
        begin = space + 1 if space != -1 else begin
    finish = min(len(text), end + AFTER)
    if finish < len(text):
        space = text.rfind(" ", end, finish)
        finish = space if space != -1 else finish
    return ("…" if begin > 0 else "") + text[begin:finish].strip() + ("…" if finish < len(text) else "")


def mentions_in(thread: dict, viewer: str, teams: Sequence[str], bots: Iterable[str], since: str) -> list[Found]:
    """The mentions of you or your teams in a thread GitHub returned, made since `since`.

    Looks in the description, the comments, and for a pull request its reviews and their line comments.
    """
    bots = {name.lower() for name in bots}
    said = [("description", f"{thread['id']}:body", thread.get("author"), thread.get("createdAt"), thread.get("url"),
             thread.get("body"), None)]
    for comment in (thread.get("comments") or {}).get("nodes") or []:
        if comment:
            said.append(("comment", comment["id"], comment.get("author"), comment.get("createdAt"), comment.get("url"),
                         comment.get("body"), None))
    for review in (thread.get("reviews") or {}).get("nodes") or []:
        if not review:
            continue
        said.append(("review", review["id"], review.get("author"), review.get("submittedAt") or review.get("createdAt"),
                     review.get("url"), review.get("body"), None))
        for comment in (review.get("comments") or {}).get("nodes") or []:
            if comment:
                said.append(("line", comment["id"], comment.get("author"), comment.get("createdAt"), comment.get("url"),
                             comment.get("body"), comment.get("path")))

    found = []
    for place, item_id, author, at, url, body, path in said:
        login = (author or {}).get("login") or ""
        if not at or at < since or not login or login.lower() == viewer.lower():
            continue
        if (author or {}).get("__typename") == "Bot" or login.endswith("[bot]") or login.lower() in bots:
            continue
        text = plain_text(body)
        hit = find_mention(text, viewer, teams)
        if hit is None:
            continue
        start, end, whom = hit
        found.append(Found(item_id, login, at, place, path, safe_url(url), whom, excerpt(text, start, end)))
    return found


def can_request(thread: dict) -> bool:
    """Whether you may ask for reviews on this pull request: you did not write it, and may triage there."""
    permission = (thread.get("repository") or {}).get("viewerPermission")
    return thread.get("__typename") == "PullRequest" and not thread.get("viewerDidAuthor") and permission in MAY_REQUEST


def window_start(config: Config, now: datetime | None = None) -> str:
    """The time the list of mentions goes back to."""
    now = now or datetime.now(timezone.utc)
    return (now - timedelta(days=config.mentions.days)).strftime(TIME_FORMAT)


# ------------------------------------------------------------------- list


@dataclass(frozen=True)
class MentionView:
    """One issue or pull request in the list of mentions, by its latest mention of you."""

    id: str                  # the thread's node ID: for a pull request on your list, its row's too
    kind: str                # 'issue' or 'pr'
    state: str               # open, draft, merged, or closed
    ref: str
    title: str
    hidden: bool
    url: str | None          # the thread on GitHub (masked: by way of this app)
    comment_url: str | None  # the mention itself
    actor: str | None
    place: str               # where it was, in words: "in a comment", "on src/app.py"
    whom: str                # 'you', or the team mentioned
    pieces: tuple[tuple[str, bool], ...]   # the excerpt, in pieces, each saying whether it is the mention
    at: str                  # how long ago, short: "3h"
    said: str                # the same, in words
    earlier: int             # how many more mentions the thread has in the window
    new: bool                # found since you last opened the list
    in_list: bool            # a pull request on your list: the list can show it
    followed: bool           # you track it by hand
    pending: str = ""        # what you asked for and the next sync will bring: 'followed' or 'requested'
    can_track: bool = False
    can_request: bool = False


@dataclass(frozen=True)
class Mentions:
    rows: tuple[MentionView, ...]
    new: int                 # how many have a mention found since you last opened the list
    latest: str | None       # when the newest mention was found: opening the list counts as having seen up to here
    days: int
    enabled: bool
    teams: bool = False      # mentions of your teams are looked for too


def count_new(conn: sqlite3.Connection, config: Config, store: StateStore, now: datetime | None = None) -> int:
    """How many issues and pull requests have a mention of you found since you last opened the list."""
    if not config.mentions.enabled:
        return 0
    seen = store.mentions_seen_at() or ""
    return conn.execute(
        "SELECT COUNT(DISTINCT thread_id) FROM mentions WHERE created_at >= ? AND found_at > ?",
        (window_start(config, now), seen),
    ).fetchone()[0]


def build_mentions(
    conn: sqlite3.Connection,
    config: Config,
    store: StateStore,
    *,
    show_sensitive: bool = False,
    now: datetime | None = None,
    requested: Iterable[str] = (),
) -> Mentions:
    """The list of mentions, newest first, one row for each issue or pull request.

    `requested` holds the pull requests you asked for your own review on from here, which the next
    sync will bring onto your list.
    """
    now = now or datetime.now(timezone.utc)
    if not config.mentions.enabled:
        return Mentions((), 0, None, config.mentions.days, False, config.mentions.teams)
    viewer = conn.execute("SELECT value FROM meta WHERE key = 'viewer'").fetchone()
    viewer = viewer[0] if viewer else ""
    seen = store.mentions_seen_at() or ""
    since = window_start(config, now)
    choices = store.all()
    # On your list as the list shows it: one you have just stopped tracking by hand has gone from it already.
    on_list = set()
    for row in conn.execute("SELECT id, repo, number, tracked_because FROM pull_requests WHERE tracked = 1 AND state = 'OPEN'"):
        choice = choices.get(f"{row['repo']}#{row['number']}".lower())
        if json.loads(row["tracked_because"] or "[]") != ["followed"] or (choice and choice.followed):
            on_list.add(row["id"])
    requested = set(requested)
    threads = {row["id"]: row for row in conn.execute("SELECT * FROM mention_threads")}
    by_thread: dict[str, list[sqlite3.Row]] = {}
    for mention in conn.execute(
        "SELECT * FROM mentions WHERE created_at >= ? ORDER BY created_at DESC, id", (since,)
    ):
        if mention["thread_id"] in threads:
            by_thread.setdefault(mention["thread_id"], []).append(mention)

    rows = []
    latest = None
    for thread_id, said in by_thread.items():
        thread = threads[thread_id]
        last = said[0]
        found_latest = max(mention["found_at"] for mention in said)
        latest = max(latest or found_latest, found_latest)
        hidden = bool(thread["is_sensitive"]) and not show_sensitive
        is_pr = thread["kind"] == "pr"
        in_list = thread_id in on_list
        followed = choices.get(f"{thread['repo']}#{thread['number']}".lower())
        followed = bool(followed and followed.followed)
        is_open = thread["state"] == "OPEN"
        pending = ""
        if is_pr and not in_list and is_open:
            pending = "requested" if thread_id in requested else "followed" if followed else ""
        offer = is_pr and is_open and not in_list and not pending and not thread["viewer_is_author"]
        rows.append(MentionView(
            id=thread_id,
            kind=thread["kind"],
            state="draft" if is_open and thread["is_draft"] else thread["state"].lower(),
            ref=HIDDEN_REF if hidden else f"{thread['repo']}#{thread['number']}",
            title=(HIDDEN_TITLE if is_pr else "Sensitive issue, masked") if hidden else thread["title"],
            hidden=hidden,
            url=_link(thread_id, thread["url"], hidden),
            comment_url=_link(thread_id, last["url"] or thread["url"], hidden),
            actor=last["actor"],
            place=_place(last["place"], last["path"], hidden),
            whom=last["whom"],
            pieces=() if hidden else pieces(last["excerpt"], [viewer] + ([last["whom"]] if last["whom"] != "you" else [])),
            at=short_age(last["created_at"], now),
            said=long_age(last["created_at"], now),
            earlier=len(said) - 1,
            new=found_latest > seen,
            in_list=in_list,
            followed=followed,
            pending=pending,
            can_track=offer,
            can_request=offer and bool(thread["can_request"]),
        ))
    rows.sort(key=lambda row: by_thread[row.id][0]["created_at"], reverse=True)
    new = sum(1 for row in rows if row.new)
    return Mentions(tuple(rows), new, latest, config.mentions.days, True, config.mentions.teams)


def pieces(text: str, handles: Sequence[str]) -> tuple[tuple[str, bool], ...]:
    """An excerpt cut into pieces, each saying whether it is one of `handles` mentioned."""
    names = [name for name in handles if name]
    if not names or not text:
        return ((text, False),) if text else ()
    pattern = re.compile("|".join(_handle(name) for name in names), re.IGNORECASE)
    result: list[tuple[str, bool]] = []
    at = 0
    for match in pattern.finditer(text):
        if match.start() > at:
            result.append((text[at:match.start()], False))
        result.append((match.group(0), True))
        at = match.end()
    if at < len(text):
        result.append((text[at:], False))
    return tuple(result)


def _place(place: str, path: str | None, hidden: bool) -> str:
    if place == "line":
        return f"on {path}" if path and not hidden else "in a line comment"
    return PLACES.get(place, "in a comment")


def _link(thread_id: str, url: str | None, hidden: bool) -> str | None:
    """Where a link to the thread or one of its comments points. A masked one goes by way of this app,
    so that the address under the pointer does not name a sensitive repository."""
    if safe_url(url) is None:
        return None
    return f"/mentions/{quote(thread_id, safe='')}/github" if hidden else url
