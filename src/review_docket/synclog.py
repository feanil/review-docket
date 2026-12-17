"""The log of recent work with GitHub and Claude, and what the list's top bar says of it.

The top bar says how old the list is in a word ("now", "4m", "3h"), and says more only when something needs you:
the list has gone stale, a sync failed, or Claude could not read. While a job runs it says nothing more: Sync now's
arrows turn. The age opens a panel with the rest: the last sync, how long it took and how much it fetched, how
much of GitHub's hourly rate limit is left, and the attempts before it.

The log is a table in the cache (sync_log, in db.py). The sync manager adds a row as each sync ends, each pull
request fetched again on its own after a change on GitHub, and each reading pass that read something or failed;
so does `review-docket sync`. A row names no pull request, so a sensitive one leaves nothing in it.

The page's script works out the bar's words again as time passes, as `bar` does here (app.js, drawAge).
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, fields
from datetime import datetime, timezone, tzinfo
from pathlib import Path

from . import db
from .usage import _clock_words, _sentence, _span
from .views import long_age, short_age

SHOWN = 10                   # earlier attempts the panel lists, newest first: as many as fit without scrolling
# Rows kept: more than the panel shows, so that the latest sync is among them however many pull requests were fetched
# again after it, one at a time, as changes on GitHub do.
KEPT = 50
# With no sync in the background, the list is called stale this long after the last one. With one, after two of
# its intervals: one missed is not news, as a sync can wait behind a reading pass.
STALE_WITHOUT_SCHEDULE = 3600       # seconds
GITHUB_POINTS = 5000         # GitHub's hourly rate limit for a person, when it does not say
NEAR = 0.75                  # of that used, and the panel's GitHub row turns amber, as the Claude usage meter's do

# What started a job, as the panel's heading says it, after the time: "2:06 pm, on schedule."
CAUSES = {
    "schedule": "on schedule",
    "start": "as the app started",
    "you": "as you asked",
    "change": "after a change you made",
    "github": "after a change on GitHub",
    "command": "from the command line",
    "after-sync": "after a sync",
    "after-change": "after a change on GitHub",
}
# The causes that go unsaid in the log under the heading: what happens without anyone asking.
USUAL = ("schedule", "after-sync")


@dataclass
class Attempt:
    """One job, as the log keeps it."""

    job: str                 # 'sync', 'refresh' (one pull request) or 'read'
    cause: str               # a key of CAUSES
    started_at: str          # db.TIME_FORMAT
    seconds: float
    error: str | None = None
    requests: int | None = None
    bytes: int | None = None
    points: int | None = None
    remaining: int | None = None
    quota: int | None = None
    reset_at: str | None = None
    tracked: int | None = None
    updated: int | None = None
    failed: int | None = None
    cost_usd: float | None = None


COLUMNS = tuple(field.name for field in fields(Attempt))


def record(path: Path, attempt: Attempt) -> None:
    """Add a row to the log, and let go of the oldest past KEPT. A log that cannot be written is no reason for the
    work it records to fail, so that is let pass."""
    try:
        conn = db.connect(path)
    except sqlite3.Error:
        return
    try:
        conn.execute(
            f"INSERT INTO sync_log ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
            [getattr(attempt, column) for column in COLUMNS],
        )
        conn.execute("DELETE FROM sync_log WHERE id <= (SELECT MAX(id) FROM sync_log) - ?", (KEPT,))
        conn.commit()
    except sqlite3.Error:
        pass
    finally:
        conn.close()


def recent(conn: sqlite3.Connection) -> list[Attempt]:
    """The log, newest first."""
    rows = conn.execute(f"SELECT {', '.join(COLUMNS)} FROM sync_log ORDER BY id DESC LIMIT ?", (KEPT,)).fetchall()
    return [Attempt(**dict(row)) for row in rows]


def sync_failed(conn: sqlite3.Connection) -> bool:
    """Whether the latest sync failed. Said from the log rather than from the app's memory of it, so that it
    outlasts a restart, and a sync from the command line counts."""
    row = conn.execute("SELECT error FROM sync_log WHERE job = 'sync' ORDER BY id DESC LIMIT 1").fetchone()
    return bool(row and row["error"])


def traffic(github) -> dict:
    """What a GitHub client sent and was answered, for a row of the log. Asked of whatever stands in for the client,
    which may not count everything."""
    return {
        "requests": getattr(github, "requests", None),
        "bytes": getattr(github, "received", None),
        "points": getattr(github, "cost", None),
        "remaining": getattr(github, "remaining", None),
        "quota": getattr(github, "limit", None),
        "reset_at": getattr(github, "reset_at", None),
    }


# ----------------------------------------------------------------- the bar


@dataclass(frozen=True)
class Bar:
    words: str               # what the bar shows: "now", "4m", "Last synced 3h ago", "Sync failed"
    level: str               # 'ok', 'stale', 'failed', 'read-failed' or 'read-stopped'
    label: str               # in full, for the pointer and a screen reader: "Synced 4 minutes ago"


def bar(last_sync: str | None, failed: str | None, stale_after: int, running: bool, now: datetime) -> Bar:
    """What the top bar says. `failed` is 'sync' if the latest sync failed, 'read' if Claude's latest reading did,
    'budget' if Claude has stopped reading for the day, or None.

    While a job runs it says only how old the list is: the arrows beside it turn, and what the job finds is soon
    said. A failed sync comes first, as the reason the list is getting old; then a stale list; then Claude.
    """
    synced = f"Synced {ago(last_sync, now)}" if last_sync else "Never synced"
    if running:
        return Bar(age_word(last_sync, now) if last_sync else "", "ok", synced)
    if failed == "sync":
        return Bar("Sync failed", "failed", "Sync failed")
    if not last_sync:
        return Bar("Never synced", "ok", synced)
    if stale_after and _seconds_since(last_sync, now) > stale_after:
        return Bar(f"Last synced {short_age(last_sync, now)} ago", "stale", f"Last {synced.lower()}")
    if failed == "read":
        return Bar("Reading failed", "read-failed", "Claude could not read")
    if failed == "budget":
        return Bar("Reading stopped", "read-stopped", "Claude has stopped reading for today")
    return Bar(age_word(last_sync, now), "ok", synced)


def age_word(timestamp: str, now: datetime) -> str:
    """How old something is, in short: "now" under a minute, then "4m", "3h", "2d", "6w"."""
    return "now" if _seconds_since(timestamp, now) < 60 else short_age(timestamp, now)


def ago(timestamp: str, now: datetime) -> str:
    """The same in words: "just now", "4 minutes ago"."""
    return "just now" if _seconds_since(timestamp, now) < 60 else f"{long_age(timestamp, now)} ago"


def stale_after(sync_minutes: int, background: bool) -> int:
    """How old the list may get, in seconds, before the bar says so."""
    return 2 * sync_minutes * 60 if background and sync_minutes > 0 else STALE_WITHOUT_SCHEDULE


# --------------------------------------------------------------- the panel


@dataclass(frozen=True)
class Line:
    when: str                # "2:06 pm", or "Wed 11:40 pm" for another day
    words: str
    failed: bool = False


@dataclass(frozen=True)
class Quota:
    percent: int | None      # of GitHub's hourly points used; None once the hour has reset since
    level: str               # 'ok', 'near' or 'at', as the usage meter's limits
    words: str


@dataclass(frozen=True)
class SyncView:
    bar: Bar
    failed: str | None       # what has failed, as `bar` takes it
    title: str               # "Synced 4 minutes ago", "Sync failed"
    tone: str                # the title's: 'ok', 'stale' or 'failed'
    doing: str | None        # at the top right: "Syncing now…", "next in 6 min"
    facts: tuple[str, ...]   # the last sync, under the heading
    claude: Line | None      # the reading that followed it, or the one that failed
    quota: Quota | None
    earlier: tuple[Line, ...]


def build_view(
    conn: sqlite3.Connection,
    state: dict,
    *,
    stale_after: int,
    scheduled: bool,
    now: datetime | None = None,
    zone: tzinfo | None = None,
) -> SyncView:
    """The panel the age opens. `state` is the sync manager's snapshot."""
    now = now or datetime.now(timezone.utc)
    at = now.timestamp()
    last_sync = db.get_meta(conn, "last_sync")
    log = recent(conn)
    head = next((attempt for attempt in log if attempt.job == "sync"), None)
    failed = failure(head, state)
    shown = bar(last_sync, failed, stale_after, state["running"], now)

    tone = "ok"
    if head and head.error:
        title, tone = "Sync failed", "failed"
    elif not last_sync:
        title = "Never synced"
    elif stale_after and _seconds_since(last_sync, now) > stale_after:
        title, tone = f"Last synced {ago(last_sync, now)}", "stale"
    else:
        title = f"Synced {ago(last_sync, now)}"

    if state["running"]:
        doing = f"Claude is reading {state['progress'] or ''}".rstrip() + "…" if state["phase"] == "read" else "Syncing now…"
    elif state.get("next_sync_at") and state["next_sync_at"] > at:
        doing = f"next in {_span(state['next_sync_at'] - at)}"
    elif not scheduled:
        doing = "syncs when you ask"
    else:
        doing = None

    facts: list[str] = []
    if head and head.error:
        facts.append(f"{_when(head.started_at, at, zone)}: {_sentence(_plain(head.error))}")
        spent = _joined(_took(head.seconds), _count(head.requests, "request"))
        since = f"The list is from {_when(last_sync, at, zone)}." if last_sync else "Nothing has synced yet."
        facts.append(f"{spent}. {since}" if spent else since)
    elif head:
        changes = f"{head.updated} updated" if head.updated else "no changes"
        tracked = f"{head.tracked} tracked, " if head.tracked is not None else ""
        facts.append(f"{_when(head.started_at, at, zone)}, {CAUSES.get(head.cause, head.cause)}. {tracked}{changes}.")
        spent = _joined(_took(head.seconds), _count(head.requests, "request"), _size(head.bytes))
        if spent:
            facts.append(f"{spent}.")
    elif last_sync:
        facts.append(f"The list is from {_when(last_sync, at, zone)}.")

    # The reading that followed the last sync, or one since that failed. A reading before the last sync was for an
    # older list, and goes with the rest.
    # The log's order says which came after which: times to the second do not, for jobs a second apart.
    place = {id(attempt): index for index, attempt in enumerate(log)}
    reading = next((attempt for attempt in log if attempt.job == "read"), None)
    after_head = reading is not None and (head is None or place[id(reading)] < place[id(head)])
    claude = None
    if reading and (after_head or (failed in ("read", "budget") and reading.error)):
        claude = Line(_when(reading.started_at, at, zone), _read_words(reading, head=True), bool(reading.error))
    else:
        reading = None

    earlier = tuple(
        Line(_when(attempt.started_at, at, zone), _words(attempt), bool(attempt.error))
        for attempt in log
        if attempt is not head and attempt is not reading
    )[:SHOWN]
    return SyncView(shown, failed, title, tone, doing, tuple(facts), claude, _quota(log, at, zone), earlier)


def failure(head: Attempt | None, state: dict) -> str | None:
    """What has failed, for `bar`: the latest sync, from the log, or the latest reading, from the manager."""
    if head and head.error:
        return "sync"
    if state.get("read_error"):
        return "budget" if state.get("over_budget") else "read"
    return None


def _quota(log: list[Attempt], at: float, zone: tzinfo | None) -> Quota | None:
    """How much of GitHub's hourly rate limit is left, from the latest job that heard."""
    latest = next((attempt for attempt in log if attempt.remaining is not None), None)
    if latest is None:
        return None
    quota = latest.quota or GITHUB_POINTS
    reset = _epoch(latest.reset_at) if latest.reset_at else None
    if reset is not None and reset <= at:
        return Quota(None, "ok", f"Reset {_clock_words(reset, at, zone, span=False)}, after these figures.")
    used = max(quota - latest.remaining, 0) / quota
    level = "at" if latest.remaining <= 0 else "near" if used >= NEAR else "ok"
    left = f"{latest.remaining:,} of {quota:,} points left."
    resets = f" Resets {_clock_words(reset, at, zone)}." if reset is not None else ""
    return Quota(min(round(used * 100), 100), level, left + resets)


def _words(attempt: Attempt) -> str:
    """One earlier attempt, in a line of the log."""
    if attempt.job == "read":
        return _read_words(attempt, head=False)
    cause = "" if attempt.cause in USUAL else f"{_capital(CAUSES.get(attempt.cause, attempt.cause))}. "
    if attempt.job == "refresh":
        if attempt.error:
            return f"Could not fetch one pull request: {_plain(attempt.error)}"
        said = "updated" if attempt.updated else "no changes"
        return f"One pull request, {CAUSES.get(attempt.cause, attempt.cause)}: {said}. {_took(attempt.seconds)}"
    if attempt.error:
        return f"{cause}Sync failed: {_plain(attempt.error)}"
    changes = f"{attempt.updated} updated" if attempt.updated else "No changes"
    spent = _joined(_took(attempt.seconds), _size(attempt.bytes))
    return f"{cause}{changes}. {spent}" if spent else f"{cause}{changes}."


def _read_words(attempt: Attempt, *, head: bool) -> str:
    """A reading pass, under the heading or in the log."""
    if attempt.error and not attempt.updated:
        return f"Claude could not read: {_sentence(_plain(attempt.error))}"
    then = "then " if head and attempt.cause == "after-sync" else ""
    asked = "" if head or attempt.cause in USUAL else f"{_capital(CAUSES.get(attempt.cause, attempt.cause))}. "
    read = f"{asked}Claude {then}read {_count(attempt.updated or 0, 'pull request')}"
    if attempt.failed:
        read += f", {attempt.failed} failed"
    spent = _joined(_took(attempt.seconds), f"${attempt.cost_usd:.2f}" if attempt.cost_usd else None)
    if attempt.error:
        return f"{read}, then stopped: {_sentence(_plain(attempt.error))}"
    return f"{read}: {spent}." if spent else f"{read}."


def _plain(error: str) -> str:
    """An error as words. GitHub answers some failures with a page of its own, which the error quotes: its tags go."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", error)).strip()


def _capital(words: str) -> str:
    """Words to start a sentence, their first letter a capital and the rest as they were: "GitHub" stays so."""
    return words[:1].upper() + words[1:]


def _when(timestamp: str, at: float, zone: tzinfo | None) -> str:
    return _clock_words(_epoch(timestamp), at, zone, span=False)


def _epoch(timestamp: str) -> float:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()


def _seconds_since(timestamp: str, now: datetime) -> float:
    return now.timestamp() - _epoch(timestamp)


def _took(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    if seconds < 0.1:
        return "under 0.1 s"
    if seconds < 10:
        return f"{seconds:.1f} s"
    if seconds < 60:
        return f"{round(seconds)} s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def _size(count: int | None) -> str | None:
    if count is None:
        return None
    if count < 1000:
        return f"{count} bytes"
    if count < 1_000_000:
        return f"{round(count / 1000)} KB"
    return f"{count / 1_000_000:.1f} MB"


def _count(number: int | None, thing: str) -> str | None:
    if number is None:
        return None
    return f"{number} {thing}" if number == 1 else f"{number} {thing}s"


def _joined(*parts: str | None) -> str:
    return ", ".join(part for part in parts if part)
