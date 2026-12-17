"""Claude review sessions: starting one for a pull request, watching it, and opening it.

A review starts as a headless Claude Code run that this app owns: it picks the
session ID, the model and the effort, and reads the exact cost when the run ends.
The run is detached, so it survives the web app being restarted; whoever is
running next picks it up again from its log.

A first pass ends by writing its review to a file. When it has, the app posts
that file to the pull request as a pending review (see pending.py): a draft only
you can see, to read and submit on GitHub.

Once the first pass has finished, the session can be carried on by hand: in a
terminal beside the list (see terminal.py), or in the Claude desktop app. From
then on this module only watches the session's transcript, to say whether Claude
is working, waiting on you, or done for now, and to estimate what later turns cost.
It also keeps track of when you last looked at each session, so that the list can
say when Claude has finished something you have not seen.

A session can also start blank: no prompt and no first pass, only Claude Code in a
terminal with a fresh checkout of the pull request, for whatever you want of it, such as
drafting changes to a pull request you are reviewing. See `start_blank`.

A session need not start here. Claude ends the description of a pull request you
open, and each review you post, with a "Claude usage details" block whose last line
names the session that did the work. When such a session is on this machine, it is
added to the list for that pull request, so that it can be carried on in the same
way. See `find_named`.

Session records live in their own database in the data directory. They are about
this machine's Claude sessions, so they never sync, and deleting the GitHub cache
does not lose them.
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import threading
import uuid
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import checkout as checkouts
from . import claude, db, notes, pending
from .config import EFFORTS, MODEL_NAME, Config, Environment, Profile
from .github import GitHubClient, GitHubError, find_token

SCHEMA_VERSION = 6
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id                TEXT PRIMARY KEY,      -- the Claude Code session ID, chosen here
    pr_id             TEXT NOT NULL,
    repo              TEXT NOT NULL,
    number            INTEGER NOT NULL,
    is_sensitive      INTEGER NOT NULL DEFAULT 0,
    name              TEXT NOT NULL,
    profile           TEXT NOT NULL,
    profile_label     TEXT NOT NULL,
    model             TEXT NOT NULL,         -- as asked for, e.g. 'opus'
    resolved_model    TEXT,                  -- as Claude Code reported it, e.g. 'claude-opus-5-5'
    effort            TEXT NOT NULL,
    permission_mode   TEXT NOT NULL,
    environments      TEXT NOT NULL DEFAULT '[]',  -- what it was given on top of its profile, as JSON: [[name, label], ...]
    state             TEXT NOT NULL,         -- preparing, running, finished, failed, stopped
    error             TEXT,
    note              TEXT,                  -- something the user should know that is not an error
    cwd               TEXT,
    checkout          TEXT,
    head_sha          TEXT,
    pid               INTEGER,
    created_at        TEXT NOT NULL,
    started_at        TEXT,
    finished_at       TEXT,
    stop_requested_at TEXT,
    run_cost_usd      REAL,                  -- exact, as Claude Code reported it for the first pass
    run_estimate_usd  REAL,                  -- from token counts, while the first pass is running
    run_turns         INTEGER,
    run_summary       TEXT,                  -- how the first pass ended, in Claude's words
    opened_at         TEXT,                  -- when it was first opened, in a terminal here or in the desktop app
    later_state       TEXT,                  -- once the session continues elsewhere: 'working', 'quiet' (working, but silent), 'asking' (waiting on your answer), 'waiting' (its turn over), or 'cleared' (quiet, but you said it was not stuck)
    later_at          TEXT,
    later_cost_usd    REAL,                  -- an estimate, for turns after the first pass
    later_tokens      INTEGER NOT NULL DEFAULT 0,
    later_unpriced    TEXT,                  -- models used later that have no known price
    activity          TEXT NOT NULL DEFAULT '[]',
    revision          INTEGER NOT NULL DEFAULT 0,
    seen_at           TEXT,                  -- when you last looked at it: its terminal here had the keyboard, or you opened it in the desktop app
    posted_at         TEXT,                  -- when its draft went to GitHub as a pending review
    post_note         TEXT,                  -- how that went, or why it was not done
    found_in          TEXT                   -- for one not started here: 'description' or 'review', where GitHub named it, 'connected' by you, or 'matched' or 'worked' from what it says
);
CREATE INDEX IF NOT EXISTS sessions_pr ON sessions (pr_id);
-- Every pull request that names a session, where it does. One session can write a whole stack.
CREATE TABLE IF NOT EXISTS session_prs (
    session_id        TEXT NOT NULL,
    pr_id             TEXT NOT NULL,
    found_in          TEXT NOT NULL,
    PRIMARY KEY (session_id, pr_id)
);
-- Sessions you took off the list. A pull request that names one does not bring it back.
CREATE TABLE IF NOT EXISTS forgotten_sessions (
    id                TEXT PRIMARY KEY
);
-- Sessions you took off one pull request's list while they stay on others. Neither GitHub naming
-- one there nor a match brings it back to that pull request; connecting it there by hand does.
CREATE TABLE IF NOT EXISTS unlinked_sessions (
    session_id        TEXT NOT NULL,
    pr_id             TEXT NOT NULL,
    PRIMARY KEY (session_id, pr_id)
);
-- The session each pull request's Claude tab showed you last, to show again when you come back.
CREATE TABLE IF NOT EXISTS used_sessions (
    pr_id             TEXT PRIMARY KEY,
    session_id        TEXT NOT NULL,
    used_at           TEXT NOT NULL
);
"""
# Columns added since the first version, for a file made before them.
ADDED_COLUMNS = (
    ("seen_at", "TEXT"), ("posted_at", "TEXT"), ("post_note", "TEXT"), ("found_in", "TEXT"),
    ("environments", "TEXT NOT NULL DEFAULT '[]'"),
)
# The schema version that began keeping track of what you have looked at. A file from before it has nothing
# to say about that, so each of its sessions counts as looked at, as of the upgrade, except a first pass that
# nobody has opened, which was news then and still is. Values left from when the app last kept track are replaced.
SEEN_FROM_VERSION = 5
# How often, in ticks of the watcher, to look on GitHub for sessions of yours. A tick is a second.
NAMED_EVERY = 30
# Where GitHub named a session, as the page says it. A session you connected yourself was named by you.
FOUND_IN_WORDS = {"description": "this pull request's description", "review": "a review of yours"}
CONNECTED = "connected"
# Connected by `review-docket match`, from what the session says (see matching.py): as a review of someone else's pull
# request, or as work on it, by the session that opened it or on a pull request of yours. Work is no review in hand.
MATCHED = "matched"
WORKED = "worked"
# The profile a blank session is recorded with: none of yours, since a profile is a way of starting a review.
# Brackets, because no name you could give a profile of your own is likely to have them.
BLANK = "(blank)"
BLANK_LABEL = "Blank session"
# What a session's row says when it is there to carry on and nothing is going on in it.
IDLE = "Idle"
# What it says when Claude has finished a turn in it that you have not looked at yet.
UNREAD = "Finished"

ACTIVE_STATES = ("preparing", "running")
STOP_GRACE = timedelta(seconds=8)
QUIET_AFTER = timedelta(minutes=3)
# Fields that change what the board shows. Changing any of them tells open pages to redraw it.
# Costs and activity that move while Claude works are left out: the board would never sit still.
BOARD_FIELDS = frozenset({
    "state", "error", "run_cost_usd", "opened_at", "later_state", "finished_at", "started_at", "posted_at", "post_note",
})


class SessionError(Exception):
    """A session could not be started, stopped or opened. The message is for the user."""


@dataclass(frozen=True)
class Session:
    id: str
    pr_id: str
    repo: str
    number: int
    is_sensitive: bool
    name: str
    profile: str
    profile_label: str
    model: str
    resolved_model: str | None
    effort: str
    permission_mode: str
    state: str
    error: str | None
    note: str | None
    cwd: str | None
    checkout: str | None
    head_sha: str | None
    pid: int | None
    created_at: str
    started_at: str | None
    finished_at: str | None
    stop_requested_at: str | None
    run_cost_usd: float | None
    run_estimate_usd: float | None
    run_turns: int | None
    run_summary: str | None
    opened_at: str | None
    later_state: str | None
    later_at: str | None
    later_cost_usd: float | None
    later_tokens: int
    later_unpriced: str | None
    activity: tuple[tuple[str | None, str], ...]
    posted_at: str | None = None
    post_note: str | None = None
    found_in: str | None = None       # 'description' or 'review' for a session found on GitHub, not started here
    seen_at: str | None = None        # when you last looked at it
    environments: tuple[tuple[str, str], ...] = ()     # what it was given on top of its profile, as (name, label)

    @property
    def is_active(self) -> bool:
        return self.state in ACTIVE_STATES

    @property
    def unread(self) -> bool:
        """Whether Claude has finished something in it that you have not looked at since.

        That is a first pass started here, or the latest turn after it, once it has ended. A
        session found on GitHub, connected or matched, or started blank, has no first pass to be
        news: only a later turn can be. Looking at it means its terminal here having the keyboard,
        or opening it in the desktop app. A turn taken in the desktop app is never news here: the
        watcher counts it as looked at as it ends, since the desktop app keeps track of what you
        have read there itself.
        """
        if self.later_state == "waiting":
            ended = _plain_time(self.later_at)
        elif self.later_state is None and self.state == "finished" and self.profile != BLANK and self.found_in is None:
            ended = self.finished_at
        else:
            return False
        return bool(ended) and not (self.seen_at and self.seen_at >= ended)

    @property
    def worked_at(self) -> str:
        """When Claude last worked in it, as far as this record says. Its transcript can say later."""
        return max(filter(None, (self.created_at, self.started_at, self.finished_at, _plain_time(self.later_at))))

    @property
    def touched_at(self) -> str:
        """When anything last happened in this session."""
        return max(filter(None, (self.created_at, self.started_at, self.finished_at, self.opened_at, _plain_time(self.later_at))))


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plain_time(timestamp: str | None) -> str | None:
    """Drop fractions of a second, so that times from Claude's transcripts compare with ours."""
    if not timestamp:
        return None
    return timestamp[:19] + "Z" if len(timestamp) > 20 else timestamp


def _parse(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


# ------------------------------------------------------------------- store


class SessionStore:
    """The session records. Each call opens its own connection, so any thread may use it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._ready = False
        self._setup = threading.Lock()

    @contextmanager
    def _db(self):
        """A connection for one piece of work: committed if it succeeds, and always closed."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            if not self._ready:
                with self._setup:
                    version = conn.execute("PRAGMA user_version").fetchone()[0]
                    if version > SCHEMA_VERSION:
                        raise RuntimeError(
                            f"{self.path} was written by a newer version of this app (schema {version})."
                        )
                    if version != SCHEMA_VERSION:
                        conn.execute("PRAGMA journal_mode = WAL")
                        conn.executescript(SCHEMA)
                        have = {column[1] for column in conn.execute("PRAGMA table_info(sessions)")}
                        for column, kind in ADDED_COLUMNS:
                            if column not in have:
                                conn.execute(f"ALTER TABLE sessions ADD COLUMN {column} {kind}")
                        if version < SEEN_FROM_VERSION:
                            conn.execute(
                                "UPDATE sessions SET seen_at = ? WHERE NOT (state = 'finished' AND opened_at IS NULL "
                                "AND later_state IS NULL AND found_in IS NULL AND profile != ?)",
                                (now_utc(), BLANK),
                            )
                        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    self._ready = True
            yield conn
            conn.commit()
        finally:
            conn.close()

    def add(self, **values) -> Session:
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with self._db() as conn:
            conn.execute(f"INSERT INTO sessions ({columns}, revision) VALUES ({marks}, 1)", list(values.values()))
        return self.get(values["id"])

    def update(self, session_id: str, *, redraw: bool | None = None, **values) -> None:
        """Change a session's record. `redraw` says whether open pages should redraw what they show of it; left
        out, they do if any field the board shows changes."""
        if not values:
            return
        assignments = ", ".join(f"{column} = ?" for column in values)
        if redraw is None:
            redraw = bool(BOARD_FIELDS & set(values))
        bump = ", revision = revision + 1" if redraw else ""
        with self._db() as conn:
            conn.execute(f"UPDATE sessions SET {assignments}{bump} WHERE id = ?", [*values.values(), session_id])

    def remove(self, session_id: str) -> None:
        """Take a session off the list for good. A pull request that names it does not bring it back."""
        with self._db() as conn:
            conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            conn.execute("DELETE FROM session_prs WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM unlinked_sessions WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM used_sessions WHERE session_id = ?", (session_id,))
            conn.execute("INSERT OR IGNORE INTO forgotten_sessions (id) VALUES (?)", (session_id,))

    def relink(self, session_id: str, pr_id: str, found_in: str) -> None:
        """Say anew how a session came to be a pull request's, where it is one of its already: on the link, and on the
        session's own record if this is the pull request it was first added for."""
        with self._db() as conn:
            changed = conn.execute(
                "UPDATE session_prs SET found_in = ? WHERE session_id = ? AND pr_id = ? AND found_in != ?",
                (found_in, session_id, pr_id, found_in),
            ).rowcount
            changed += conn.execute(
                "UPDATE sessions SET found_in = ? WHERE id = ? AND pr_id = ? AND found_in != ?",
                (found_in, session_id, pr_id, found_in),
            ).rowcount
            if changed:
                conn.execute("UPDATE sessions SET revision = revision + 1 WHERE id = ?", (session_id,))

    def link(self, session_id: str, pr_id: str, found_in: str) -> bool:
        """Record that a pull request names a session. Says whether that is news.

        One you took off that pull request's list stays off it: see `unlink`.
        """
        with self._db() as conn:
            added = conn.execute(
                "INSERT OR IGNORE INTO session_prs (session_id, pr_id, found_in) SELECT ?, ?, ? "
                "WHERE NOT EXISTS (SELECT 1 FROM unlinked_sessions WHERE session_id = ? AND pr_id = ?)",
                (session_id, pr_id, found_in, session_id, pr_id),
            ).rowcount
            if added:
                conn.execute("UPDATE sessions SET revision = revision + 1 WHERE id = ?", (session_id,))
        return bool(added)

    def unlink(self, session_id: str, pr_id: str) -> bool:
        """Take a session off one pull request's list, and keep it off. Says whether it is on any other's.

        A session left on no list at all is the caller's to remove for good.
        """
        with self._db() as conn:
            conn.execute("DELETE FROM session_prs WHERE session_id = ? AND pr_id = ?", (session_id, pr_id))
            conn.execute("INSERT OR IGNORE INTO unlinked_sessions (session_id, pr_id) VALUES (?, ?)", (session_id, pr_id))
            conn.execute("DELETE FROM used_sessions WHERE session_id = ? AND pr_id = ?", (session_id, pr_id))
            conn.execute("UPDATE sessions SET revision = revision + 1 WHERE id = ?", (session_id,))
        return any(session_id in (session.id for session in listed) for listed in self.by_pr().values())

    def unforget(self, session_id: str, pr_id: str | None = None) -> None:
        """Let a session you took off the list come back, because you asked for it by name.

        With `pr_id`, the one pull request whose list you asked for it on, if you had taken it off that one alone.
        """
        with self._db() as conn:
            conn.execute("DELETE FROM forgotten_sessions WHERE id = ?", (session_id,))
            if pr_id is not None:
                conn.execute("DELETE FROM unlinked_sessions WHERE session_id = ? AND pr_id = ?", (session_id, pr_id))

    def unlinked(self) -> set[tuple[str, str]]:
        """Each session and the pull request whose list you took it off, while it stays on others."""
        with self._db() as conn:
            return {(row[0], row[1]) for row in conn.execute("SELECT session_id, pr_id FROM unlinked_sessions")}

    def use(self, pr_id: str, session_id: str, at: str) -> bool:
        """Record that a pull request's Claude tab is showing a session. Says whether it showed another before."""
        with self._db() as conn:
            before = conn.execute("SELECT session_id FROM used_sessions WHERE pr_id = ?", (pr_id,)).fetchone()
            conn.execute(
                "INSERT INTO used_sessions (pr_id, session_id, used_at) VALUES (?, ?, ?) "
                "ON CONFLICT (pr_id) DO UPDATE SET session_id = excluded.session_id, used_at = excluded.used_at",
                (pr_id, session_id, at),
            )
        return before is None or before[0] != session_id

    def used(self) -> dict[str, str]:
        """The session each pull request's Claude tab showed last, by pull request."""
        with self._db() as conn:
            return {row[0]: row[1] for row in conn.execute("SELECT pr_id, session_id FROM used_sessions")}

    def forgotten(self) -> set[str]:
        with self._db() as conn:
            return {row[0] for row in conn.execute("SELECT id FROM forgotten_sessions")}

    def get(self, session_id: str) -> Session | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return _session(row) if row else None

    def all(self) -> list[Session]:
        with self._db() as conn:
            rows = conn.execute("SELECT * FROM sessions ORDER BY created_at DESC, rowid DESC").fetchall()
        return [_session(row) for row in rows]

    def by_pr(self) -> dict[str, list[Session]]:
        """Every session, newest first, keyed by the pull request it reviews.

        A session that other pull requests name is listed under each of them too, saying
        where that one names it. One you took off a pull request's list is not under it,
        even the one it was started for.
        """
        with self._db() as conn:
            links = conn.execute("SELECT session_id, pr_id, found_in FROM session_prs").fetchall()
        unlinked = self.unlinked()
        elsewhere: dict[str, list[tuple[str, str]]] = {}
        for session_id, pr_id, found_in in links:
            elsewhere.setdefault(session_id, []).append((pr_id, found_in))
        found: dict[str, list[Session]] = {}
        for session in self.all():
            if (session.id, session.pr_id) not in unlinked:
                found.setdefault(session.pr_id, []).append(session)
            for pr_id, found_in in elsewhere.get(session.id, ()):
                if pr_id != session.pr_id and (session.id, pr_id) not in unlinked:
                    found.setdefault(pr_id, []).append(replace(session, found_in=found_in))
        return found

    def for_pr(self, pr_id: str) -> list[Session]:
        return self.by_pr().get(pr_id, [])

    def in_states(self, *states: str) -> list[Session]:
        marks = ", ".join("?" for _ in states)
        with self._db() as conn:
            rows = conn.execute(f"SELECT * FROM sessions WHERE state IN ({marks}) ORDER BY created_at, rowid", states).fetchall()
        return [_session(row) for row in rows]

    def version(self) -> tuple[str, bool]:
        """A value that changes whenever the board should redraw, and whether anything is in motion."""
        with self._db() as conn:
            count, total, moving = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(revision), 0), "
                "COALESCE(SUM(state IN ('preparing', 'running') OR COALESCE(later_state, '') = 'working'), 0) FROM sessions"
            ).fetchone()
        return f"{count}.{total}", bool(moving)


def _session(row: sqlite3.Row) -> Session:
    values = dict(row)
    values.pop("revision")
    values["is_sensitive"] = bool(values["is_sensitive"])
    try:
        values["activity"] = tuple((at, text) for at, text in json.loads(values["activity"] or "[]"))
    except (ValueError, TypeError):
        values["activity"] = ()
    try:
        values["environments"] = tuple((name, label) for name, label in json.loads(values.get("environments") or "[]"))
    except (ValueError, TypeError):
        values["environments"] = ()
    return Session(**values)


# ----------------------------------------------------------------- manager


@dataclass(frozen=True)
class PullRequest:
    """What starting a review needs to know about a pull request."""

    id: str
    repo: str
    number: int
    title: str
    url: str
    author: str
    base_ref: str
    head_ref: str
    is_sensitive: bool


# Said after every review's prompt. Your notes are in the folder Claude keeps its own in, named as it is asked to name
# them; without this it could take them for its own, and write over them.
YOUR_NOTES = """\
I keep my own notes on this pull request in {notes_file}, if I have written any.
Read them when they help, but never change that file: it is mine."""


def review_file(notes_dir: Path, repo: str, number: int) -> Path:
    """Where a review is written for the app to post: beside the notes for the same pull request."""
    return notes_dir / repo.split("/")[-1] / f"pr-{number}-review.json"


def draft_of(session: Session) -> Path | None:
    """The review this session wrote for posting, if it wrote one.

    A file left there by an earlier review of the same pull request is not this
    session's: only one written since this session's first pass began counts.
    """
    if not session.cwd or not session.started_at or session.is_active or session.found_in or session.profile == BLANK:
        return None
    path = review_file(Path(session.cwd), session.repo, session.number)
    written = _file_time(path)
    return path if written and written >= session.started_at else None


def post_to_github(pr_id: str, draft: pending.Draft, commit: str | None) -> pending.Outcome:
    """Post a draft as a pending review, signed in as the GitHub command-line tool is."""
    with GitHubClient(find_token()) as github:
        return pending.post(github, pr_id, draft, commit)


def launch(command: list[str], *, cwd: Path, prompt_path: Path, log_path: Path, error_path: Path):
    """Start a headless Claude Code run, detached from this process, and return its handle."""
    with prompt_path.open("rb") as prompt, log_path.open("ab") as log, error_path.open("ab") as errors:
        return subprocess.Popen(
            command, cwd=cwd, stdin=prompt, stdout=log, stderr=errors,
            env=claude.child_env(), start_new_session=True, close_fds=True,
        )


class SessionManager:
    """Starts review sessions and keeps their records current."""

    def __init__(
        self,
        config: Config,
        *,
        store: SessionStore | None = None,
        prepare=checkouts.prepare,
        launcher=launch,
        hand_over=claude.hand_to_desktop,
        focus=claude.focus_in_desktop,
        desktop_knows=claude.desktop_knows,
        find_transcript=claude.find_transcript,
        recent_sessions=claude.recent_sessions,
        is_running=claude.process_runs_session,
        kill=os.killpg,
        spawn=None,
        clock=now_utc,
        post_review=post_to_github,
    ) -> None:
        self.config = config
        self.store = store or SessionStore(config.sessions_db_path)
        self._prepare = prepare
        self._launch = launcher
        self._post_review = post_review
        self._posting: set[str] = set()
        self._hand_over = hand_over
        self._focus = focus
        self._desktop_knows = desktop_knows
        self._find_transcript = find_transcript
        self._recent_sessions = recent_sessions
        self._is_running = is_running
        self._kill = kill
        self._spawn = spawn or _in_background
        self._now = clock
        self._lock = threading.Lock()
        self._repo_locks: dict[str, threading.Lock] = {}
        self._handles: dict[str, subprocess.Popen] = {}
        self._preparing: set[str] = set()
        self._runs: dict[str, claude.Follower] = {}
        self._later: dict[str, claude.Follower] = {}
        self._transcripts: dict[str, Path] = {}
        self._elsewhere: set[str] = set()       # sessions GitHub names that are not on this machine
        self._stop = threading.Event()
        self._ticks = 0
        # Says whether a session's terminal here has the keyboard at this moment: a turn that ends then is one you
        # saw end. Whoever keeps the terminals sets this; until then none has.
        self.has_keyboard = lambda session_id: False
        # Given the usage figures a first pass's stream carries, with the model it runs on and when they were
        # written: the meter on the list's top bar takes them. Whoever keeps that meter sets this.
        self.on_usage = None

    # ----------------------------------------------------------- starting

    @property
    def enabled(self) -> bool:
        return self.config.sessions.notes_dir is not None

    def start(
        self, pr: PullRequest, *, profile: str | None = None, model: str | None = None, effort: str | None = None,
        environments: Sequence[str] = (),
    ) -> Session:
        """Record a new review session and begin preparing it. Returns at once.

        With no `profile`, it is the default profile's review; a model and effort chosen for it come together,
        both or neither, as the Claude panel's Other asks for them. `environments` names what to give it on top of
        its profile, any of them.
        """
        settings = self.config.sessions
        if not self.enabled:
            raise SessionError("Set notes_dir under [sessions] in config.toml to start reviews from here.")
        if not profile and bool(model) != bool(effort):
            raise SessionError("Choose both a model and an effort for another model and effort, or choose a profile.")
        chosen = settings.profile(profile)
        if chosen is None:
            raise SessionError(f"There is no review profile called {profile!r}.")
        model = (model or chosen.model).strip()
        effort = (effort or chosen.effort).strip()
        if not MODEL_NAME.fullmatch(model):
            raise SessionError(f"{model!r} does not look like a model name.")
        if effort not in EFFORTS:
            raise SessionError(f"Effort must be one of: {', '.join(EFFORTS)}.")
        if not pr.base_ref:
            raise SessionError("This pull request has not been fully fetched yet. Sync, then try again.")
        given = self._environments_named(environments)

        with self._lock:
            active = self.store.in_states(*ACTIVE_STATES)
            if any(session.pr_id == pr.id for session in active):
                raise SessionError("A review of this pull request is already running.")
            if len(active) >= settings.max_running:
                raise SessionError(
                    f"{len(active)} reviews are already running, which is the limit (max_running). "
                    "Wait for one to finish, or stop one."
                )
            session = self.store.add(
                id=str(uuid.uuid4()),
                pr_id=pr.id,
                repo=pr.repo,
                number=pr.number,
                is_sensitive=int(pr.is_sensitive),
                name=claude.session_name(pr.repo, pr.number, pr.title, sensitive=pr.is_sensitive),
                profile=chosen.name,
                profile_label=chosen.label,
                model=model,
                effort=effort,
                permission_mode=chosen.permission_mode,
                environments=json.dumps([[environment.name, environment.label] for environment in given]),
                state="preparing",
                created_at=self._now(),
            )
            self._preparing.add(session.id)
        self._spawn(self._prepare_and_launch, session, pr, chosen, tuple(given))
        return session

    def _environments_named(self, names: Sequence[str]) -> list[Environment]:
        """The environments a session is to be given, each once, by name: each one there is, with its folders there."""
        given = []
        for name in dict.fromkeys(names):
            environment = self.config.sessions.environment(name)
            if environment is None:
                raise SessionError(f"There is no environment called {name!r}.")
            missing = next((folder for folder in environment.add_dirs if not folder.is_dir()), None)
            if missing is not None:
                raise SessionError(f"The {environment.label} environment's add_dirs names {missing}, which is not a folder.")
            given.append(environment)
        return given

    def start_blank(
        self, pr: PullRequest, *, name: str | None = None, model: str | None = None, effort: str | None = None,
        environments: Sequence[str] = (),
    ) -> Session:
        """Record a blank session for a pull request and begin getting it ready. Returns at once.

        It has no prompt and no first pass: once a checkout of the pull request is ready, as a
        review has, Claude Code starts in a terminal, waiting for you. It starts in the notes
        folder, as a review does, and so takes nothing from the checkout but its files. Claude
        Code asks before anything that needs your permission. `name` is the title it goes by;
        the model and effort are the default profile's unless chosen. `environments` names what
        to give it, as for a review: their folders, their tools, and what they say (see
        terminal_command).
        """
        settings = self.config.sessions
        if not self.enabled:
            raise SessionError("Set notes_dir under [sessions] in config.toml to start sessions from here.")
        default = settings.profile(None) or settings.profiles[0]
        model = (model or default.model).strip()
        effort = (effort or default.effort).strip()
        if not MODEL_NAME.fullmatch(model):
            raise SessionError(f"{model!r} does not look like a model name.")
        if effort not in EFFORTS:
            raise SessionError(f"Effort must be one of: {', '.join(EFFORTS)}.")
        if not pr.base_ref:
            raise SessionError("This pull request has not been fully fetched yet. Sync, then try again.")
        given = self._environments_named(environments)
        name = " ".join("".join(char if char.isprintable() else " " for char in name or "").split())[:110]

        with self._lock:
            active = self.store.in_states(*ACTIVE_STATES)
            if any(session.pr_id == pr.id for session in active):
                # It would share the checkout, which a first pass, or getting one ready, is using.
                raise SessionError("A review of this pull request is running. Start the session once its first pass is over.")
            session = self.store.add(
                id=str(uuid.uuid4()),
                pr_id=pr.id,
                repo=pr.repo,
                number=pr.number,
                is_sensitive=int(pr.is_sensitive),
                name=name or claude.blank_name(pr.repo, pr.number),
                profile=BLANK,
                profile_label=BLANK_LABEL,
                model=model,
                effort=effort,
                permission_mode="",            # Claude Code's own: it asks you
                environments=json.dumps([[environment.name, environment.label] for environment in given]),
                state="preparing",
                created_at=self._now(),
            )
            self._preparing.add(session.id)
        self._spawn(self._prepare_blank, session, pr)
        return session

    def _prepare_and_launch(
        self, session: Session, pr: PullRequest, profile: Profile, environments: tuple[Environment, ...] = ()
    ) -> None:
        self._setting_up(session, self._do_prepare_and_launch, session, pr, profile, environments)

    def _prepare_blank(self, session: Session, pr: PullRequest) -> None:
        self._setting_up(session, self._do_prepare_blank, session, pr)

    def _do_prepare_blank(self, session: Session, pr: PullRequest) -> None:
        ready = self._check_out(session, pr)
        if ready is None:
            return
        notes_dir, tree = ready
        now = self._now()
        self.store.update(
            session.id, state="finished", cwd=str(notes_dir), checkout=str(tree.path), head_sha=tree.head_sha,
            note=tree.note or None, started_at=now, finished_at=now,
        )

    def _setting_up(self, session: Session, work, *args) -> None:
        """Do what gets a session ready. If that goes wrong, the session says why, and is never left "preparing"."""
        try:
            work(*args)
        except (SessionError, checkouts.CheckoutError, OSError) as error:
            self.store.update(session.id, state="failed", error=str(error), finished_at=self._now())
        except Exception as error:  # noqa: BLE001 - a session must never be left "preparing" forever
            self.store.update(
                session.id, state="failed", error=f"{error.__class__.__name__}: {error}", finished_at=self._now()
            )
        finally:
            self._preparing.discard(session.id)

    def _check_out(self, session: Session, pr: PullRequest):
        """Get a session's notes folder and a checkout of its pull request ready. None if it was stopped meanwhile."""
        config = self.config
        notes_dir = config.notes_dir_for(sensitive=pr.is_sensitive)
        repo_name = pr.repo.split("/")[-1]
        (notes_dir / repo_name).mkdir(parents=True, exist_ok=True)

        with self._repo_lock(pr.repo):
            tree = self._prepare(
                repos_dir=config.repos_dir,
                checkouts_dir=config.checkouts_dir,
                clone_url=config.sessions.clone_url,
                repo=pr.repo,
                number=pr.number,
                base_ref=pr.base_ref,
                checkout_dir=config.sessions.checkouts_for(pr.repo),
            )
        if self._stop_was_asked(session.id):
            self.store.update(session.id, state="stopped", finished_at=self._now())
            return None
        return notes_dir, tree

    def _do_prepare_and_launch(
        self, session: Session, pr: PullRequest, profile: Profile, environments: tuple[Environment, ...] = ()
    ) -> None:
        config = self.config
        ready = self._check_out(session, pr)
        if ready is None:
            return
        notes_dir, tree = ready

        prompt = render_prompt(
            profile, pr, checkout=tree.path, notes_dir=notes_dir, head_sha=tree.head_sha, environments=environments,
            notes_file=notes.notes_file(config, pr.repo, pr.number, sensitive=pr.is_sensitive),
        )
        if tree.note:
            prompt += f"\n\nNote: {tree.note}\n"
        logs = config.session_logs_dir
        logs.mkdir(parents=True, exist_ok=True)
        prompt_path = logs / f"{session.id}.prompt.txt"
        prompt_path.write_text(prompt, encoding="utf-8")

        command = claude.start_command(
            config.sessions.claude,
            session_id=session.id,
            name=session.name,
            model=session.model,
            effort=session.effort,
            permission_mode=session.permission_mode,
            work_dirs=(tree.path, *_folders(environments)),
            allowed_tools=_tools(profile, environments),
            max_budget_usd=profile.max_budget_usd,
        )
        try:
            handle = self._launch(
                command,
                cwd=notes_dir,
                prompt_path=prompt_path,
                log_path=logs / f"{session.id}.jsonl",
                error_path=logs / f"{session.id}.err",
            )
        except FileNotFoundError as error:
            raise SessionError(
                f"Could not run {config.sessions.claude!r}. Install Claude Code, or set `claude` under [sessions]."
            ) from error
        self._handles[session.id] = handle
        self.store.update(
            session.id,
            state="running",
            pid=handle.pid,
            cwd=str(notes_dir),
            checkout=str(tree.path),
            head_sha=tree.head_sha,
            note=tree.note or None,
            started_at=self._now(),
        )

    def _repo_lock(self, repo: str) -> threading.Lock:
        with self._lock:
            return self._repo_locks.setdefault(repo.lower(), threading.Lock())

    def _stop_was_asked(self, session_id: str) -> bool:
        session = self.store.get(session_id)
        return session is None or session.stop_requested_at is not None

    # ------------------------------------------------- stopping, removing

    def stop(self, session_id: str) -> None:
        session = self._require(session_id)
        if not session.is_active:
            return
        # The watcher sees the request on its next pass, and ends the run if one has started by then.
        self.store.update(session_id, stop_requested_at=self._now())
        if session.state == "running":
            self._signal(session, signal.SIGTERM)

    def remove(self, session_id: str, pr_id: str | None = None) -> bool:
        """Forget a session here. The Claude session itself, and its notes, are left alone.

        With `pr_id`, only take it off that pull request's list: one that is on others stays
        on them, and is forgotten only once it is on none. Says whether it was forgotten.
        """
        session = self._require(session_id)
        if session.is_active:
            raise SessionError("Stop the review before removing it.")
        if pr_id is not None and self.store.unlink(session_id, pr_id):
            return False
        self.store.remove(session_id)
        for kept in (self._runs, self._later, self._transcripts, self._handles):
            kept.pop(session_id, None)
        for suffix in (".jsonl", ".err", ".prompt.txt"):
            (self.config.session_logs_dir / f"{session_id}{suffix}").unlink(missing_ok=True)
        return True

    def _signal(self, session: Session, signum: int) -> None:
        if not session.pid or not self._alive(session):
            return
        try:
            self._kill(session.pid, signum)    # the run's whole process group: it and anything it started
        except (ProcessLookupError, PermissionError):
            pass

    def _alive(self, session: Session) -> bool:
        handle = self._handles.get(session.id)
        if handle is not None:
            return handle.poll() is None
        return bool(session.pid) and self._is_running(session.pid, session.id)

    def _require(self, session_id: str) -> Session:
        session = self.store.get(session_id)
        if session is None:
            raise SessionError("That session is not in the list any more.")
        return session

    # ------------------------------------------------------------ opening

    def _openable(self, session_id: str) -> Session:
        """The session, if its first pass is over and it started at all."""
        session = self._require(session_id)
        if session.is_active:
            raise SessionError("The first pass is still running here. Open it once it finishes, or stop it first.")
        if not session.cwd:
            raise SessionError("This session never started, so there is nothing to open.")
        return session

    def open(self, session_id: str) -> None:
        """Bring the session up in the Claude desktop app, handing it over first if need be."""
        session = self._openable(session_id)
        if self._desktop_knows(session.id):
            opened = self._focus(session.id)
        else:
            if self._find_transcript(session.id) is None:
                if session.profile == BLANK:
                    raise SessionError("Claude Code has no record of this session until you ask it something in its terminal here.")
                raise SessionError("Claude Code has no record of this session, so it cannot be opened.")
            opened = self._hand_over(self.config.sessions.claude, session.id, Path(session.cwd))
        if not opened.ok:
            raise SessionError(opened.message or "The Claude desktop app did not open the session.")
        self.note_opened(session.id)
        self.note_seen(session.id)          # it is in front of you there

    def terminal_command(self, session_id: str) -> tuple[list[str], Path]:
        """The command that carries a session on in a terminal, and the folder to run it in.

        It runs where the first pass ran, with the same model, effort and permissions,
        and with the checkout's files to work on if the checkout is still there, and those
        of the folders its environments add, as they are set up now. A blank session that
        Claude Code has no record of yet is begun, not resumed. A blank session's environments
        also give it their tools, and what they say, which a review was told in its prompt: a
        blank session has none, so it goes on the end of Claude Code's system prompt, every
        time it starts, for Claude Code to keep after it compacts the conversation.
        """
        session = self._openable(session_id)
        known = self._find_transcript(session.id) is not None
        if not known and session.profile != BLANK:
            raise SessionError("Claude Code has no record of this session, so it cannot be opened.")
        cwd = Path(session.cwd)
        if not cwd.is_dir():
            raise SessionError(f"The folder this session ran in, {cwd}, is no longer there.")
        settings = self.config.sessions
        profile = None if session.found_in or session.profile == BLANK else settings.profile(session.profile)
        environments = tuple(filter(None, (settings.environment(name) for name, _ in session.environments)))
        checkout = Path(session.checkout) if session.checkout else None
        work_dirs = tuple(
            folder for folder in (checkout, *_folders(environments)) if folder is not None and folder.is_dir()
        )
        # A terminal that follows the desktop from light to dark has Claude Code follow it as well. Otherwise its
        # theme is your own, which a terminal kept dark or light is to match.
        theme = "auto" if settings.terminal_theme == "auto" else None
        told = self._environment_notes(session, environments, cwd) if session.profile == BLANK else ""
        if not known:
            command = claude.new_command(
                self.config.sessions.claude, session_id=session.id, name=session.name,
                model=session.model, effort=session.effort, work_dirs=work_dirs, theme=theme,
                allowed_tools=_tools(None, environments), append_system_prompt=told,
            )
            return command, cwd
        command = claude.resume_command(
            self.config.sessions.claude,
            session_id=session.id,
            model=session.model,
            effort=session.effort,
            permission_mode=session.permission_mode,
            work_dirs=work_dirs,
            allowed_tools=_tools(profile, environments),
            theme=theme,
            append_system_prompt=told,
        )
        return command, cwd

    def _environment_notes(self, session: Session, environments: Sequence[Environment], notes_dir: Path) -> str:
        """What a blank session's environments say, filled in for its pull request as a review's prompt is. What the
        app knows of the pull request is as of now; without it, the session's own record says what it can."""
        if not any(environment.prompt for environment in environments):
            return ""
        pr = self._pull_request(session)
        fields = prompt_fields(
            pr, checkout=Path(session.checkout) if session.checkout else notes_dir, notes_dir=notes_dir,
            head_sha=session.head_sha or "",
        )
        return environment_notes(environments, fields)

    def _pull_request(self, session: Session) -> PullRequest:
        """The pull request a session is for, as the app last fetched it, or as far as the session itself says."""
        row = None
        if self.config.cache_db_path.exists():
            conn = db.connect(self.config.cache_db_path)
            try:
                row = conn.execute(
                    "SELECT title, url, author, base_ref, head_ref FROM pull_requests WHERE id = ?", (session.pr_id,)
                ).fetchone()
            finally:
                conn.close()
        return PullRequest(
            id=session.pr_id, repo=session.repo, number=session.number,
            title=(row["title"] if row else "") or "",
            url=(row["url"] if row else "") or f"https://github.com/{session.repo}/pull/{session.number}",
            author=(row["author"] if row else "") or "", base_ref=(row["base_ref"] if row else "") or "",
            head_ref=(row["head_ref"] if row else "") or "", is_sensitive=bool(session.is_sensitive),
        )

    def note_opened(self, session_id: str) -> None:
        """Record that you have opened a session, the first time you do.

        Opening it is not looking at it: a Claude panel on show opens its session's terminal by
        itself when a first pass ends, whether or not you are there. See note_seen.
        """
        session = self.store.get(session_id)
        if session is not None and not session.opened_at:
            self.store.update(session_id, opened_at=self._now())

    def clear_stuck(self, session_id: str) -> None:
        """Set a session that reads as stuck back to idle, because you know it is not: it finished, or it was closed.

        It stays idle until Claude next writes in it. One that is not stuck now is left as it is.
        """
        session = self.store.get(session_id)
        if session is None:
            raise SessionError("That session is not in the list any more.")
        if session.later_state == "quiet":
            self.store.update(session_id, later_state="cleared", seen_at=self._now())

    def note_seen(self, session_id: str) -> None:
        """Record that you have looked at a session: whatever Claude has finished in it so far, you have seen.

        Its row is redrawn only if that changes what it says.
        """
        session = self.store.get(session_id)
        if session is not None:
            self.store.update(session_id, seen_at=self._now(), redraw=session.unread or None)

    def as_claude_has_them(self, session_ids) -> dict[str, claude.LocalSession]:
        """What Claude Code's own record says of each of these sessions that is on this machine: the name it
        gives it (the one you gave it, else Claude's summary of it, else the first thing you asked), and the
        folder and branch it works in. Each transcript is found once, and read again only once it changes.
        """
        found: dict[str, claude.LocalSession] = {}
        for session_id in session_ids:
            path = self._transcripts.get(session_id) or self._find_transcript(session_id)
            if path is None:
                continue
            self._transcripts[session_id] = path
            local = claude.read_local_session(path)
            if local is not None:
                found[session_id] = local
        return found

    def use(self, pr_id: str, session_id: str) -> bool:
        """Record that a pull request's Claude tab is showing one of its sessions, to show it again next time.

        Says whether that is news: whether the tab last showed another. A session not on the
        pull request's list is refused.
        """
        if session_id not in {session.id for session in self.store.for_pr(pr_id)}:
            raise SessionError("That session is not one of this pull request's.")
        return self.store.use(pr_id, session_id, self._now())

    def also_in_desktop(self, session_id: str) -> bool:
        """Say whether the Claude desktop app lists this session, and so may have it open."""
        return bool(self._desktop_knows(session_id))

    # ----------------------------------------------------------- watching

    def run_forever(self, interval: float = 1.0) -> None:
        while not self._stop.wait(interval):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - keep watching; one bad pass must not end it
                pass

    def start_watching(self) -> None:
        threading.Thread(target=self.run_forever, daemon=True, name="review-docket-sessions").start()

    def stop_watching(self) -> None:
        self._stop.set()

    def tick(self, *, transcripts: bool | None = None, named: bool | None = None) -> None:
        """One pass over the sessions: read what running ones wrote, and close out any that ended."""
        self._ticks += 1
        if named if named is not None else self._ticks % NAMED_EVERY == 1:
            self.find_named()
        for session in self.store.in_states("running"):
            self._watch_run(session)
        for session in self.store.in_states("preparing"):
            # Nothing here is preparing it, so the app was restarted partway through.
            if session.id not in self._preparing and session.created_at < _ago(self._now(), timedelta(seconds=20)):
                self.store.update(
                    session.id, state="failed", finished_at=self._now(),
                    error="The app was restarted while it was getting the code ready. Start the review again.",
                )
        if transcripts if transcripts is not None else self._ticks % 5 == 0:
            for session in self.store.in_states("finished", "stopped", "failed"):
                self._watch_transcript(session)

    # ------------------------------------------------- sessions GitHub names

    def find_named(self, conn: sqlite3.Connection | None = None) -> list[str]:
        """Add to the list the sessions of yours that GitHub names, and say which were new.

        A session is named on the last line of the "Claude usage details" block that
        Claude ends a description or a review with. Only two places count: the
        description of a pull request you opened, and a review of yours, submitted or
        still pending. A session
        counts only if its transcript is on this machine, so a name copied from someone
        else's pull request finds nothing. One that is on the list already is linked to
        each further pull request that names it, and one you took off the list stays off.
        """
        if conn is None:
            if not self.config.cache_db_path.exists():
                return []
            conn = db.connect(self.config.cache_db_path)
            try:
                return self.find_named(conn)
            finally:
                conn.close()
        forgotten = self.store.forgotten()
        added: list[str] = []
        for place in _named_on_github(conn):
            if place.session_id in forgotten:
                continue
            if self.store.get(place.session_id) is None:
                if place.session_id in self._elsewhere or not self._add_found(place):
                    continue
                added.append(place.session_id)
            self.store.link(place.session_id, place.pr_id, place.found_in)
        return added

    # ------------------------------------------------ sessions you connect

    def local_sessions(self, most: int = 30) -> list[claude.LocalSession]:
        """Your Claude Code sessions on this machine, the most recently worked in first: those you could connect."""
        return self._recent_sessions(most=most)

    def connect(self, pr: PullRequest, session_id: str, *, found_in: str = CONNECTED) -> Session:
        """Make a session of yours on this machine one of a pull request's, as though it named it.

        It is added to the list as GitHub's sessions are, from what its transcript says, and
        carries on in a terminal the same way. One you took off the list comes back: you asked
        for it by name, even one you took off this pull request's list alone. One already on the
        list is linked to this pull request too. `found_in` says how: CONNECTED by you, or MATCHED
        from what the session says. A match does not bring back one you took off this list.
        """
        if not claude.SESSION_FILE.fullmatch(session_id):
            raise SessionError("That is not a Claude Code session.")
        if found_in != CONNECTED and (session_id, pr.id) in self.store.unlinked():
            raise SessionError("You took it off that pull request's list.")
        self.store.unforget(session_id, pr.id)
        if self.store.get(session_id) is None:
            self._elsewhere.discard(session_id)
            place = _Named(session_id, pr.id, pr.repo, pr.number, pr.is_sensitive, found_in)
            if not self._add_found(place):
                raise SessionError("That session is not on this machine any more.")
        self.store.link(session_id, pr.id, found_in)
        return self.store.get(session_id)

    def _add_found(self, place: _Named) -> bool:
        """Add a session that GitHub names, from what its transcript says. Says whether it is on this machine."""
        path = self._find_transcript(place.session_id)
        if path is None:
            self._elsewhere.add(place.session_id)
            return False
        transcript = claude.read_transcript(path)
        reading = transcript.reading
        began = _plain_time(transcript.began_at) or self._now()
        estimate = claude.estimate_cost(reading.usage, self.config.sessions.prices)
        self.store.add(
            id=place.session_id, pr_id=place.pr_id, repo=place.repo, number=place.number,
            is_sensitive=int(place.is_sensitive), name=f"{place.repo}#{place.number}",
            profile="", profile_label="A session of yours", model=reading.model or "", resolved_model=reading.model,
            effort="", permission_mode="", state="finished", cwd=transcript.cwd,
            created_at=began, started_at=began, finished_at=_plain_time(reading.last_at) or began,
            run_estimate_usd=estimate.usd or None, activity=_activity_json(reading), found_in=place.found_in,
        )
        self._transcripts[place.session_id] = path
        return True

    def _watch_run(self, session: Session) -> None:
        logs = self.config.session_logs_dir
        follower = self._runs.get(session.id)
        if follower is None:
            follower = self._runs[session.id] = claude.Follower(claude.Reading())
        log_path = logs / f"{session.id}.jsonl"
        changed = follower.read(log_path, self._now())
        reading = follower.reading
        self._pass_on_usage(reading)
        alive = self._alive(session)

        if alive:
            if session.stop_requested_at:
                patient = session.stop_requested_at >= _ago(self._now(), STOP_GRACE)
                self._signal(session, signal.SIGTERM if patient else signal.SIGKILL)
            if changed:
                estimate = claude.estimate_cost(_with_open(reading), self.config.sessions.prices)
                self.store.update(
                    session.id,
                    activity=_activity_json(reading),
                    run_estimate_usd=estimate.usd or None,
                    resolved_model=reading.model or session.resolved_model,
                )
            return

        follower.read(log_path, self._now())    # whatever arrived between the read and the exit
        self._pass_on_usage(reading)
        reading.finish()
        self._handles.pop(session.id, None)
        self._runs.pop(session.id, None)
        finished_at = _file_time(log_path) or self._now()
        result = reading.result or {}
        values = {
            "finished_at": finished_at,
            "pid": None,
            "activity": _activity_json(reading),
            "resolved_model": reading.model or session.resolved_model,
            "run_cost_usd": result.get("total_cost_usd"),
            "run_turns": result.get("num_turns"),
            "run_summary": _clip(str(result.get("result") or ""), 4000) or None,
        }
        if values["run_cost_usd"] is None:
            estimate = claude.estimate_cost(reading.usage, self.config.sessions.prices)
            values["run_estimate_usd"] = estimate.usd or None
        if session.stop_requested_at:
            values["state"] = "stopped"
        elif result and not result.get("is_error") and result.get("subtype", "success") == "success":
            values["state"] = "finished"
        else:
            values["state"] = "failed"
            values["error"] = _failure(result, logs / f"{session.id}.err")
        self.store.update(session.id, **values)
        if values["state"] == "finished" and self.config.sessions.post_reviews:
            self._spawn(self._post_unasked, session.id)

    def _pass_on_usage(self, reading: claude.Reading) -> None:
        """Hand the newest usage figures a first pass has written to whoever keeps the meter, once."""
        info, at = reading.rate_limit, reading.rate_limit_at
        if info is None:
            return
        reading.rate_limit = reading.rate_limit_at = None
        if self.on_usage is not None:
            try:
                self.on_usage(info, model=reading.model, at=at)
            except Exception:  # noqa: BLE001 - the meter's figures must never stop a review being watched
                pass

    # ------------------------------------------------- the pending review

    def _post_unasked(self, session_id: str) -> None:
        """Post a first pass's review once it has finished. Whatever goes wrong is noted on the session."""
        try:
            self.post_draft(session_id, asked=False)
        except SessionError:
            pass                      # already written down, where the session's details show it
        except Exception as error:  # noqa: BLE001 - a review that finished must not be lost to this
            self.store.update(session_id, post_note=f"The draft was not posted: {error.__class__.__name__}: {error}")

    def post_draft(self, session_id: str, *, asked: bool = True) -> None:
        """Put the review a session drafted on GitHub, as a pending review of yours.

        `asked` says you chose this yourself. Then a draft that cannot be posted is
        an error to tell you about at once. Done unasked, after a first pass, a
        session with no draft is simply one whose profile did not ask for one.
        """
        session = self.store.get(session_id)
        if session is None:
            raise SessionError("That session is not in the list any more.")
        if session.is_active:
            raise SessionError("The first pass is still running. Its review can be posted once it has finished.")
        path = draft_of(session)
        if path is None:
            if not asked:
                return
            raise SessionError("This session has not written a review to post. A profile's prompt asks for one as {review_file}.")
        with self._lock:
            if session_id in self._posting:
                raise SessionError("This review is being posted already.")
            self._posting.add(session_id)
        try:
            try:
                outcome = self._post_review(session.pr_id, pending.read_draft(path), session.head_sha)
            except pending.DraftError as error:
                outcome = pending.Outcome(False, f"The draft in {path.name} was not posted: {error}.")
            except GitHubError as error:
                outcome = pending.Outcome(False, f"GitHub did not take the pending review: {error}")
            self.store.update(session_id, post_note=outcome.note, **({"posted_at": self._now()} if outcome.posted else {}))
        finally:
            self._posting.discard(session_id)
        if not outcome.posted:
            raise SessionError(outcome.note)

    def _watch_transcript(self, session: Session) -> None:
        """See whether a session has carried on somewhere else (the desktop app, usually) since its first pass."""
        if not session.finished_at or not session.cwd:
            return
        path = self._transcripts.get(session.id)
        if path is None:
            path = self._find_transcript(session.id)
            if path is None:
                return
            self._transcripts[session.id] = path
        follower = self._later.get(session.id)
        if follower is None:
            follower = self._later[session.id] = claude.Follower(claude.Reading(since=session.finished_at))
        changed = follower.read(path)
        for helper in claude.helper_transcripts(path):
            changed = follower.read(helper) or changed
        reading = follower.reading
        state = "asking" if reading.asking else {"ended": "waiting", "tool": "working", "prompt": "working"}.get(reading.last_kind or "")
        if state is None:
            return
        if state == "working" and reading.last_at and _parse(reading.last_at) < _parse(self._now()) - QUIET_AFTER:
            state = "quiet"     # mid-task, but silent: perhaps waiting for an approval
            if session.later_state == "cleared" and reading.last_at == session.later_at:
                state = "cleared"   # you said it was not stuck, and Claude has written nothing in it since
        if not changed and state == session.later_state:
            return
        estimate = claude.estimate_cost(_with_open(reading), self.config.sessions.prices)
        values = {
            "later_at": reading.last_at,
            "later_cost_usd": round(estimate.usd, 4) if estimate.usd else None,
            "later_tokens": estimate.tokens,
            "later_unpriced": ", ".join(estimate.unpriced) or None,
        }
        if state != session.later_state:
            values["later_state"] = state
        if state == "waiting" and (reading.last_from == claude.DESKTOP_APP or self.has_keyboard(session.id)):
            # A turn that ended where you are: in the terminal here you are typing in, or in the Claude desktop
            # app, which keeps track of what you have read there itself.
            values["seen_at"] = self._now()
        if reading.activity:
            values["activity"] = _activity_json(reading)
        # A turn that begins and ends between two looks leaves the state as it was, but is news all the same.
        after = replace(session, **{key: values[key] for key in ("later_state", "later_at", "seen_at") if key in values})
        self.store.update(session.id, redraw=True if after.unread != session.unread else None, **values)


@dataclass(frozen=True)
class _Named:
    """A place on GitHub that names a session: a pull request's description, or a review of yours on it."""

    session_id: str
    pr_id: str
    repo: str
    number: int
    is_sensitive: bool
    found_in: str


def _named_on_github(conn: sqlite3.Connection) -> list[_Named]:
    """Every session that the descriptions of your pull requests, and your reviews, name.

    A review counts whether you have submitted it or not. Unsubmitted ones come first, then
    the rest newest first.
    """
    viewer = (db.get_meta(conn, "viewer") or "").lower()
    if not viewer:
        return []
    texts = [
        (row, "description")
        for row in conn.execute(
            "SELECT id, repo, number, is_sensitive, body FROM pull_requests "
            "WHERE viewer_is_author = 1 AND body LIKE '%session%'"
        )
    ]
    texts += [
        (row, "review")
        for row in conn.execute(
            "SELECT id, repo, number, is_sensitive, viewer_pending_body AS body FROM pull_requests "
            "WHERE viewer_pending_body LIKE '%session%'"
        )
    ]
    texts += [
        (row, "review")
        for row in conn.execute(
            "SELECT p.id, p.repo, p.number, p.is_sensitive, e.body FROM pr_events e JOIN pull_requests p ON p.id = e.pr_id "
            "WHERE e.kind = 'review' AND lower(e.actor) = ? AND e.body LIKE '%session%' ORDER BY e.created_at DESC",
            (viewer,),
        )
    ]
    return [
        _Named(session_id, row["id"], row["repo"], row["number"], bool(row["is_sensitive"]), found_in)
        for row, found_in in texts
        for session_id in claude.sessions_named_in(row["body"])
    ]


def _in_background(work, *args) -> None:
    threading.Thread(target=work, args=args, daemon=True, name="review-docket-session-start").start()


def render_prompt(
    profile: Profile, pr: PullRequest, *, checkout: Path, notes_dir: Path, head_sha: str,
    environments: Sequence[Environment] = (), notes_file: Path | None = None,
) -> str:
    """Fill in a profile's prompt for one pull request, and after it what each environment given it says.

    Before what the environments say comes where your own notes on the pull request are, which Claude may read and
    must leave alone: they are in its notes folder, with a name like those it is asked to give its own. `notes_file`
    says where they are, if not where they would be in `notes_dir`.
    """
    fields = prompt_fields(pr, checkout=checkout, notes_dir=notes_dir, head_sha=head_sha, notes_file=notes_file)
    prompt = profile.prompt.format(**fields).rstrip()
    if len(profile.skills) == 1:
        prompt += f"\n\nUse the {profile.skills[0]} skill for this."
    elif profile.skills:
        prompt += "\n\nUse these skills for this: " + ", ".join(profile.skills) + "."
    prompt += "\n\n" + YOUR_NOTES.format(**fields)
    told = environment_notes(environments, fields)
    return prompt + ("\n\n" + told if told else "") + "\n"


def prompt_fields(
    pr: PullRequest, *, checkout: Path, notes_dir: Path, head_sha: str, notes_file: Path | None = None
) -> dict:
    """What a prompt's placeholders stand for, for one pull request: a profile's, and an environment's."""
    notes_file = notes_file or notes_dir / pr.repo.split("/")[-1] / f"pr-{pr.number}{notes.SUFFIX}"
    owner, _, repo_name = pr.repo.partition("/")
    return dict(
        url=pr.url,
        repo=pr.repo,
        owner=owner,
        repo_name=repo_name,
        number=pr.number,
        title=pr.title,
        author=pr.author,
        base=pr.base_ref,
        head=pr.head_ref,
        head_sha=head_sha,
        checkout=checkout,
        notes_dir=notes_dir,
        review_file=review_file(notes_dir, pr.repo, pr.number),
        notes_file=notes_file,
    )


def environment_notes(environments: Sequence[Environment], fields: dict) -> str:
    """What the environments given a session say of themselves, filled in, one after another."""
    return "\n\n".join(environment.prompt.format(**fields).rstrip() for environment in environments if environment.prompt)


def _folders(environments: Sequence[Environment]) -> tuple[Path, ...]:
    """The folders a session's environments give it, each once."""
    return tuple(dict.fromkeys(folder for environment in environments for folder in environment.add_dirs))


def _tools(profile: Profile | None, environments: Sequence[Environment]) -> tuple[str, ...]:
    """The tools a session may use without asking: its profile's, then its environments', each once."""
    allowed = (*(profile.allowed_tools if profile else ()), *(tool for environment in environments for tool in environment.allowed_tools))
    return tuple(dict.fromkeys(allowed))


def _with_open(reading: claude.Reading) -> dict[str, claude.Usage]:
    """The reading's token counts, including the reply still being written."""
    if reading._open_usage is None or not reading._open_model:
        return reading.usage
    usage = {model: claude.Usage(**vars(counts)) for model, counts in reading.usage.items()}
    usage.setdefault(reading._open_model, claude.Usage()).add(reading._open_model, reading._open_usage)
    return usage


def _activity_json(reading: claude.Reading) -> str:
    return json.dumps([[item.at, item.text] for item in reading.activity])


def _failure(result: dict, error_path: Path) -> str:
    """Say why a first pass failed, from its result or from what it printed on the way out."""
    subtype = str(result.get("subtype") or "")
    if "budget" in subtype:
        return "It reached the profile's spending limit (max_budget_usd) before finishing."
    if "max_turns" in subtype:
        return "It reached its turn limit before finishing."
    said = str(result.get("result") or "").strip()
    if said:
        return _clip(" ".join(said.split()), 500)
    try:
        printed = " ".join(error_path.read_text(encoding="utf-8", errors="replace")[-2000:].split())
    except OSError:
        printed = ""
    return _clip(printed, 500) if printed else "Claude Code exited without saying why."


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _ago(now: str, span: timedelta) -> str:
    return (_parse(now) - span).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_time(path: Path) -> str | None:
    try:
        modified = path.stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(modified, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------- for display


@dataclass(frozen=True)
class SessionView:
    """A session, in the words the pages use."""

    id: str
    kind: str                 # preparing, running, ready, working, asking, quiet, done, open, failed, stopped
    in_terminal: bool         # whether it is running in a terminal here now
    label: str                # two or three words, for a row
    sentence: str             # what is going on, in full
    profile: str
    model: str
    effort: str
    started: str | None       # how long ago, e.g. '4m'
    cost: str | None          # '$1.84', or '~$2.10' where some of it is estimated
    cost_detail: str | None
    can_open: bool            # whether it can be carried on: its first pass is over
    can_stop: bool
    can_remove: bool
    can_post: bool            # whether it wrote a review that can go to GitHub as a pending review
    posted: bool              # whether that has been done
    post_note: str | None     # how it went, or why it was not done
    live: bool                # whether it is worth polling for changes
    needs_you: bool
    touched_at: str
    began_at: str             # when you asked for it
    activity: tuple[tuple[str, str], ...]
    error: str | None
    note: str | None
    is_sensitive: bool
    found_in: str | None = None   # where GitHub named it, for a session not started here
    reviews: bool = True           # whether it is a review of the pull request in hand, and not work on it
    cost_usd: float | None = None     # the amount the cost says
    cost_estimated: bool = False      # whether any of it is an estimate
    environments: tuple[str, ...] = ()   # what it was given on top of its profile, by label

    @property
    def how(self) -> str:
        """How it was set up, as far as is known: "Full review using Dev box, with opus at high effort"."""
        words = self.profile
        if self.environments:
            words += " using " + _listed(self.environments)
        if self.model:
            words += f", with {self.model}"
            if self.effort:
                words += f" at {self.effort} effort"
        return words


def describe(session: Session, now: datetime, *, age=None, in_terminal: bool = False) -> SessionView:
    """Turn a session record into what the pages say about it."""
    age = age or _short_age
    kind, label, sentence = _standing(session, now, age)
    if session.posted_at:
        sentence += " Its review is on GitHub as a pending review."
    cost, cost_detail, cost_usd, cost_estimated = _cost(session)
    has_run = session.started_at is not None
    return SessionView(
        id=session.id,
        kind=kind,
        in_terminal=in_terminal,
        label=label,
        sentence=sentence,
        profile=session.profile_label,
        model=session.resolved_model or session.model,
        effort=session.effort,
        started=age(session.started_at or session.created_at, now),
        cost=cost,
        cost_detail=cost_detail,
        cost_usd=cost_usd,
        cost_estimated=cost_estimated,
        can_open=has_run and not session.is_active,
        can_stop=session.is_active and session.stop_requested_at is None,
        can_remove=not session.is_active,
        can_post=draft_of(session) is not None,
        posted=session.posted_at is not None,
        post_note=session.post_note,
        live=session.is_active or kind == "working",
        needs_you=kind in ("ready", "asking", "quiet", "done"),
        touched_at=session.touched_at,
        began_at=session.created_at,
        activity=tuple((_brief_age(at, now) if at else "", text) for at, text in session.activity),
        error=session.error,
        note=session.note,
        found_in=session.found_in,
        is_sensitive=session.is_sensitive,
        environments=tuple(label for _, label in session.environments),
        # Work on the pull request is no review in hand: a session matched as work, and a blank session on the pull
        # request it was started for. One that a review of yours names elsewhere is that pull request's review.
        reviews=session.found_in != WORKED and not (session.profile == BLANK and session.found_in is None),
    )


def _listed(words: Sequence[str]) -> str:
    """'Dev box', 'Dev box and Clones', 'Dev box, Clones and Docs'."""
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _standing(session: Session, now: datetime, age) -> tuple[str, str, str]:
    blank = session.profile == BLANK
    if session.state == "preparing":
        return "preparing", "Checking out", "Getting the pull request's code ready."
    if session.state == "running":
        if session.stop_requested_at:
            return "running", "Stopping", "Stopping the first pass."
        return "running", "Reviewing", f"Claude started a first pass {age(session.started_at, now)} ago."
    if session.state == "failed" and not session.later_state:
        return "failed", "Failed", "The session could not be got ready." if blank else "The first pass did not finish."
    if session.state == "stopped" and not session.later_state:
        return "stopped", "Stopped", "You stopped it before it began." if blank else "You stopped the first pass."

    if session.later_state == "quiet":
        return (
            "quiet", "Stuck?",
            f"Claude was mid-task but has written nothing for {age(session.later_at, now)}. "
            "It may be waiting for your approval.",
        )
    if session.later_state == "cleared":
        return (
            "open", IDLE,
            f"Claude was mid-task when it last wrote, {age(session.later_at, now)} ago. You set it back to idle.",
        )
    if session.later_state == "working":
        return "working", "Working", "Claude is working in this session."
    if session.later_state == "asking":
        return "asking", "Input needed", f"Claude asked you something {age(session.later_at, now)} ago, and is waiting for your answer."
    # From here on the session is there to carry on, and nothing is going on in it. Claude may have finished
    # something in it that you have not looked at yet; otherwise it is idle, however it came to be here.
    if session.later_state == "waiting":
        if session.unread:
            return "done", UNREAD, f"Claude finished its turn {age(session.later_at, now)} ago. You have not looked at it since."
        return "open", IDLE, f"Claude finished its turn {age(session.later_at, now)} ago."
    if blank and session.found_in is None:
        return (
            "open", IDLE,
            f"You started it here {age(session.started_at, now)} ago, as work on the pull request, not a review of it.",
        )
    if session.found_in == CONNECTED:
        return "open", IDLE, f"You connected it here. Claude last worked in it {age(session.finished_at, now)} ago."
    if session.found_in == MATCHED:
        return (
            "open", IDLE,
            f"Matched to this pull request from what the session says. Claude last worked in it {age(session.finished_at, now)} ago.",
        )
    if session.found_in == WORKED:
        return (
            "open", IDLE,
            "Matched to this pull request from what the session says, as work on it, not a review of it. "
            f"Claude last worked in it {age(session.finished_at, now)} ago.",
        )
    if session.found_in:
        where = FOUND_IN_WORDS.get(session.found_in, "GitHub")
        return "open", IDLE, f"Named in {where}. Claude last worked in it {age(session.finished_at, now)} ago."
    if session.unread:
        return "ready", "Review ready", f"Claude finished a first pass {age(session.finished_at, now)} ago. You have not looked at it yet."
    return "open", IDLE, f"The first pass finished {age(session.finished_at, now)} ago, and you have looked at it."


def _cost(session: Session) -> tuple[str | None, str | None, float | None, bool]:
    """What a session has cost: for a row, the same with its working shown, the amount, and whether any of it is estimated."""
    later = session.later_cost_usd or 0.0
    extra = (
        f" That leaves out {session.later_tokens:,} tokens used on {session.later_unpriced}, which has no listed price."
        if session.later_unpriced
        else ""
    )
    if session.run_cost_usd is not None:
        if later or session.later_unpriced:
            total = session.run_cost_usd + later
            return (
                _estimated(total),
                f"{_dollars(session.run_cost_usd)} for the first pass, as Claude Code reported it, "
                f"and {_about(later)} since, estimated from token counts.{extra}",
                total,
                True,
            )
        return _dollars(session.run_cost_usd), "For the first pass, as Claude Code reported it.", session.run_cost_usd, False
    if session.run_estimate_usd is not None:
        when = "so far" if session.is_active else "in all"
        total = session.run_estimate_usd + later
        return _estimated(total), f"Estimated from token counts {when}.{extra}", total, True
    return None, None, None, False


def _dollars(amount: float) -> str:
    return "under $0.01" if 0 < amount < 0.01 else f"${amount:.2f}"


def _about(amount: float) -> str:
    """An estimated amount, in a sentence. "About" would add nothing to "under $0.01"."""
    return _dollars(amount) if 0 < amount < 0.01 else f"about {_dollars(amount)}"


def _estimated(amount: float) -> str:
    """An estimated amount, where there is little room: "~$2.10". A tilde would add nothing to "under $0.01"."""
    return _dollars(amount) if 0 < amount < 0.01 else f"~{_dollars(amount)}"


def _short_age(timestamp: str | None, now: datetime) -> str:
    if not timestamp:
        return "?"
    seconds = max((now - _parse(timestamp)).total_seconds(), 0)
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"
    return "under a minute" if seconds < 60 else "1m"


def _brief_age(timestamp: str, now: datetime) -> str:
    """An age narrow enough for a column: now, 4m, 2h, 3d."""
    return "now" if (now - _parse(timestamp)).total_seconds() < 60 else _short_age(timestamp, now)


def foremost(views: list[SessionView]) -> SessionView | None:
    """The session a row should show when a pull request has several: anything in motion, else anything waiting on
    you or that you have not looked at, else the newest."""
    for wanted in (("preparing", "running"), ("working", "quiet"), ("ready", "asking", "done")):
        for view in views:
            if view.kind in wanted:
                return view
    return views[0] if views else None


def for_tab(views: list[SessionView], used: str | None) -> SessionView | None:
    """The session a pull request's Claude tab shows: the one it showed you last, else the one its row shows.

    Every session has something to show there: its first pass as it runs, its terminal once that
    is over, or why it never began.
    """
    return next((view for view in views if view.id == used), None) or foremost(views)


def total_cost(views: list[SessionView]) -> tuple[str | None, str | None]:
    """What a pull request's sessions have cost in all, for its row, and the same in words.

    A session on several pull requests counts toward each of them.
    """
    priced = [view for view in views if view.cost_usd is not None]
    if not priced:
        return None, None
    if len(views) == 1:
        return priced[0].cost, priced[0].cost_detail
    total = sum(view.cost_usd for view in priced)
    across = f"across {len(priced)} session{'' if len(priced) == 1 else 's'}"
    if any(view.cost_estimated for view in priced):
        return _estimated(total), f"In all, {across}: {_about(total)}. Some of it is estimated from token counts."
    return _dollars(total), f"In all, {across}: {_dollars(total)}, as Claude Code reported it."
