"""The local cache of GitHub data.

This database is rebuilt from GitHub on each machine and is never synced between
machines, so it may hold sensitive pull requests. Anything that does sync lives
elsewhere and must not read sensitive rows from here.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 7
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"      # how every time in the cache is written, in UTC

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- One row per pull request we know about. `tracked` rows are the ones the user
-- follows; the rest are stubs for pull requests that tracked ones relate to
-- (other members of a stack, for example) and carry only the basic columns.
CREATE TABLE IF NOT EXISTS pull_requests (
    id                  TEXT PRIMARY KEY,
    repo                TEXT NOT NULL,
    number              INTEGER NOT NULL,
    title               TEXT NOT NULL DEFAULT '',
    url                 TEXT NOT NULL DEFAULT '',
    author              TEXT,
    state               TEXT NOT NULL DEFAULT 'OPEN',
    is_draft            INTEGER NOT NULL DEFAULT 0,
    is_sensitive        INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT,
    updated_at          TEXT,
    closed_at           TEXT,
    merged_at           TEXT,
    base_ref            TEXT,
    head_ref            TEXT,
    head_sha            TEXT,
    default_branch      TEXT,
    is_cross_repository INTEGER NOT NULL DEFAULT 0,
    additions           INTEGER,
    deletions           INTEGER,
    changed_files       INTEGER,
    body                TEXT,
    milestone           TEXT,
    review_decision     TEXT,
    mergeable           TEXT,
    ci_state            TEXT,
    commit_count        INTEGER,
    last_commit_at      TEXT,
    viewer_is_author    INTEGER NOT NULL DEFAULT 0,
    viewer_request      TEXT,              -- 'direct', 'team', or NULL
    viewer_review_state TEXT,
    viewer_review_at    TEXT,
    viewer_review_sha   TEXT,
    viewer_pending_at   TEXT,              -- when the viewer started a review they have not submitted
    viewer_pending_body TEXT,              -- what that review says so far: it can name the Claude session drafting it
    stack_id            TEXT,              -- GitHub's native stack, when there is one
    stack_number        INTEGER,
    stack_position      INTEGER,
    stack_size          INTEGER,
    tracked             INTEGER NOT NULL DEFAULT 0,
    tracked_because     TEXT NOT NULL DEFAULT '[]',
    detail_updated_at   TEXT,              -- the pull request's updated_at when details were fetched
    synced_at           TEXT,
    UNIQUE (repo, number)
);
CREATE INDEX IF NOT EXISTS pull_requests_tracked ON pull_requests (tracked, state);
CREATE INDEX IF NOT EXISTS pull_requests_branches ON pull_requests (repo, head_ref);

CREATE TABLE IF NOT EXISTS pr_labels (
    pr_id TEXT NOT NULL REFERENCES pull_requests (id) ON DELETE CASCADE,
    name  TEXT NOT NULL,
    color TEXT,
    PRIMARY KEY (pr_id, name)
);

CREATE TABLE IF NOT EXISTS pr_review_requests (
    pr_id    TEXT NOT NULL REFERENCES pull_requests (id) ON DELETE CASCADE,
    reviewer TEXT NOT NULL,
    kind     TEXT NOT NULL,                -- 'user' or 'team'
    PRIMARY KEY (pr_id, reviewer, kind)
);

-- Each reviewer's latest review that carries an opinion.
CREATE TABLE IF NOT EXISTS pr_reviews (
    pr_id        TEXT NOT NULL REFERENCES pull_requests (id) ON DELETE CASCADE,
    author       TEXT NOT NULL,
    state        TEXT NOT NULL,
    submitted_at TEXT,
    is_bot       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (pr_id, author)
);

-- The pull request's timeline: comments, reviews, commits, review requests, and so on.
CREATE TABLE IF NOT EXISTS pr_events (
    id         TEXT PRIMARY KEY,
    pr_id      TEXT NOT NULL REFERENCES pull_requests (id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,
    actor      TEXT,
    actor_is_bot INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    state      TEXT,
    body       TEXT,
    url        TEXT,
    extra      TEXT
);
CREATE INDEX IF NOT EXISTS pr_events_by_pr ON pr_events (pr_id, created_at);

CREATE TABLE IF NOT EXISTS pr_threads (
    id              TEXT PRIMARY KEY,
    pr_id           TEXT NOT NULL REFERENCES pull_requests (id) ON DELETE CASCADE,
    path            TEXT,
    line            INTEGER,
    is_resolved     INTEGER NOT NULL DEFAULT 0,
    is_outdated     INTEGER NOT NULL DEFAULT 0,
    comment_count   INTEGER NOT NULL DEFAULT 0,
    started_by      TEXT,
    started_by_bot  INTEGER NOT NULL DEFAULT 0,
    started_at      TEXT,
    last_author     TEXT,              -- the last person to comment; bots are skipped
    last_comment_at TEXT,
    recent_comments TEXT
);
CREATE INDEX IF NOT EXISTS pr_threads_by_pr ON pr_threads (pr_id);

CREATE TABLE IF NOT EXISTS issues (
    id                   TEXT PRIMARY KEY,
    repo                 TEXT NOT NULL,
    number               INTEGER NOT NULL,
    title                TEXT NOT NULL DEFAULT '',
    url                  TEXT NOT NULL DEFAULT '',
    state                TEXT,
    issue_type           TEXT,
    parent_id            TEXT,
    sub_issues_total     INTEGER NOT NULL DEFAULT 0,
    sub_issues_completed INTEGER NOT NULL DEFAULT 0,
    labels               TEXT NOT NULL DEFAULT '[]',
    is_sensitive         INTEGER NOT NULL DEFAULT 0,
    updated_at           TEXT,
    synced_at            TEXT,
    UNIQUE (repo, number)
);

-- kind: 'closing' (a formal link), 'mention' (the pull request names the issue),
-- 'mentioned_by' (the issue names the pull request).
CREATE TABLE IF NOT EXISTS pr_issue_links (
    pr_id    TEXT NOT NULL REFERENCES pull_requests (id) ON DELETE CASCADE,
    issue_id TEXT NOT NULL,
    kind     TEXT NOT NULL,
    PRIMARY KEY (pr_id, issue_id, kind)
);

-- from_pr builds on, depends on, or mentions to_pr.
-- kind: 'stack_native' (GitHub's own stacks), 'base_branch' (from_pr targets to_pr's
-- branch), 'depends_on' and 'mention' (read from from_pr's description), 'crossref'
-- (GitHub recorded that from_pr mentions to_pr).
CREATE TABLE IF NOT EXISTS pr_relations (
    from_pr TEXT NOT NULL,
    to_pr   TEXT NOT NULL,
    kind    TEXT NOT NULL,
    PRIMARY KEY (from_pr, to_pr, kind)
);

-- Claude's reading of each pull request's conversation: who has the next move.
-- A reading is of the pull request as it stood at `pr_updated_at`; once the pull
-- request changes, the reading is out of date and is not applied until it is redone.
CREATE TABLE IF NOT EXISTS pr_verdicts (
    pr_id         TEXT PRIMARY KEY REFERENCES pull_requests (id) ON DELETE CASCADE,
    case_key      TEXT NOT NULL,           -- a hash of what Claude was shown
    pr_updated_at TEXT,
    read_at       TEXT NOT NULL,
    model         TEXT,
    next_move     TEXT,                    -- you, author, reviewers, outside, unclear
    waiting_on    TEXT,
    confidence    TEXT,                    -- high, medium, low
    reason        TEXT,
    evidence      TEXT NOT NULL DEFAULT '[]',
    cost_usd      REAL,
    error         TEXT
);

-- Issues and pull requests where you, or a team you are on, were mentioned lately: any state, tracked or not.
-- A row is the thread as it stood when its conversation was last read, at `updated_at`.
CREATE TABLE IF NOT EXISTS mention_threads (
    id               TEXT PRIMARY KEY,         -- the issue's or pull request's node ID
    kind             TEXT NOT NULL,            -- 'issue' or 'pr'
    repo             TEXT NOT NULL,
    number           INTEGER NOT NULL,
    title            TEXT NOT NULL DEFAULT '',
    url              TEXT NOT NULL DEFAULT '',
    state            TEXT NOT NULL,            -- OPEN, CLOSED, or MERGED
    is_draft         INTEGER NOT NULL DEFAULT 0,
    author           TEXT,
    is_sensitive     INTEGER NOT NULL DEFAULT 0,
    viewer_is_author INTEGER NOT NULL DEFAULT 0,
    can_request      INTEGER NOT NULL DEFAULT 0,  -- you may ask for reviews there: triage access or more
    updated_at       TEXT,
    read_at          TEXT
);

-- One mention: a comment, review, line comment or description that names you or one of your teams.
CREATE TABLE IF NOT EXISTS mentions (
    id         TEXT PRIMARY KEY,               -- the comment's node ID, or the thread's ID and ':body'
    thread_id  TEXT NOT NULL REFERENCES mention_threads (id) ON DELETE CASCADE,
    actor      TEXT,
    created_at TEXT NOT NULL,
    found_at   TEXT NOT NULL,                  -- when this machine first saw it: what "new" goes by
    place      TEXT NOT NULL,                  -- description, comment, review, or line
    path       TEXT,                           -- the file a line comment is on
    url        TEXT,
    whom       TEXT NOT NULL,                  -- 'you', or the team mentioned: 'org/slug'
    excerpt    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS mentions_by_thread ON mentions (thread_id, created_at);

-- The latest work done with GitHub and Claude in the background, newest last, for the panel the top bar's age
-- opens: each sync, each pull request fetched again on its own, and each reading pass that read something. It
-- names no pull request, so a sensitive one leaves nothing here. Only the latest few are kept (synclog.KEPT).
CREATE TABLE IF NOT EXISTS sync_log (
    id          INTEGER PRIMARY KEY,
    job         TEXT NOT NULL,             -- 'sync', 'refresh' (one pull request) or 'read'
    cause       TEXT NOT NULL,             -- what started it: see synclog.CAUSES
    started_at  TEXT NOT NULL,
    seconds     REAL NOT NULL,
    error       TEXT,
    requests    INTEGER,                   -- to GitHub, retries among them
    bytes       INTEGER,                   -- received from GitHub
    points      INTEGER,                   -- of GitHub's hourly rate limit, that this cost
    remaining   INTEGER,                   -- of those points, left once it was done
    quota       INTEGER,                   -- in GitHub's hour
    reset_at    TEXT,                      -- when GitHub's hour ends
    tracked     INTEGER,                   -- a sync: the pull requests on your list
    updated     INTEGER,                   -- pull requests fetched again, or read
    failed      INTEGER,                   -- a reading: the pull requests Claude could not read
    cost_usd    REAL                       -- a reading: what it cost
);

-- Remembered answers to lookups that are not tied to one row, such as "which
-- pull request owns this branch" or "is owner/repo#12 an issue or a pull request".
CREATE TABLE IF NOT EXISTS lookups (
    kind       TEXT NOT NULL,
    key        TEXT NOT NULL,
    result     TEXT,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (kind, key)
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime(TIME_FORMAT)


def connect(path: Path) -> sqlite3.Connection:
    """Open the cache database, creating it and its tables if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # Only write when the schema needs it. The web app opens a connection per request,
    # and those must stay pure readers so that they never wait on a sync that is writing.
    # Making a new cache is not safe beside another connection (see create_app), so the
    # first open must come before any other thread can open it.
    if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        conn.execute("PRAGMA journal_mode = WAL")  # lets readers carry on while a sync writes
        migrate(conn)
    return conn


def connect_memory() -> sqlite3.Connection:
    """Open an in-memory database with the same schema, for tests."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"The cache database is at schema version {version}, newer than this code "
            f"understands ({SCHEMA_VERSION}). Update the app, or delete the cache to rebuild it."
        )
    conn.executescript(SCHEMA)
    if version < 2:
        # Version 2 records which activity came from bots. Existing rows lack that,
        # so clear the freshness marker to have the next sync refetch every detail.
        _add_column(conn, "pr_reviews", "is_bot", "INTEGER NOT NULL DEFAULT 0")
        _add_column(conn, "pr_events", "actor_is_bot", "INTEGER NOT NULL DEFAULT 0")
        _add_column(conn, "pr_threads", "started_by_bot", "INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE pull_requests SET detail_updated_at = NULL")
    if version < 3:
        # Version 3 tracks an unsubmitted review as a column, not as a timeline event.
        _add_column(conn, "pull_requests", "viewer_pending_at", "TEXT")
        conn.execute("DELETE FROM pr_events WHERE kind = 'review' AND state = 'PENDING'")
        conn.execute("UPDATE pull_requests SET detail_updated_at = NULL")
    # Version 4 adds the pr_verdicts table, which the schema above creates.
    if version < 5:
        # Version 5 keeps the text of an unsubmitted review. Every sync reads it, so nothing is refetched.
        _add_column(conn, "pull_requests", "viewer_pending_body", "TEXT")
    # Version 6 adds mention_threads and mentions, which the schema above creates.
    # Version 7 adds sync_log, which the schema above creates.
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def _add_column(conn: sqlite3.Connection, table: str, column: str, declaration: str) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def upsert(conn: sqlite3.Connection, table: str, key: str, values: dict) -> None:
    """Insert a row, or update the given columns if a row with the same key exists."""
    columns = list(values)
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{column} = excluded.{column}" for column in columns if column != key)
    conn.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders}) "
        f"ON CONFLICT ({key}) DO UPDATE SET {updates}",
        [values[column] for column in columns],
    )
